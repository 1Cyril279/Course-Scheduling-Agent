from __future__ import annotations

import asyncio
import hashlib
import io
import json
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Header,
    Request,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.schemas import (
    AIAnswersRequest,
    AIConsentRequest,
    AIConversionView,
    AIDatasetPatch,
    AIDatasetView,
    AIModelView,
    AIProviderCreate,
    AIProviderPatch,
    AIProviderTestView,
    AIProviderView,
    ImportWorkspaceView,
)
from backend.api.security import AuthContext, require_permission, stream_authorized
from backend.api.uploads import read_upload_limited
from backend.infrastructure.database import SessionLocal, get_db
from backend.infrastructure.file_storage import get_file_storage
from backend.infrastructure.models import (
    AIClarification,
    AIConsentRecord,
    AIConversionDataset,
    AIConversionJob,
    AIInputAsset,
    AIJobEvent,
    AIProviderProfile,
    ImportBatch,
    ImportWorkspace,
    OutboxMessage,
    Term,
)
from backend.modules.ai_intake.adapters.factory import adapter_for_protocol
from backend.modules.ai_intake.domain import (
    PROVIDER_PRESETS,
    ConversionStatus,
)
from backend.services.ai_access import ai_access_snapshot, ensure_ai_job_scope
from backend.services.ai_intake import (
    PROMPT_VERSION,
    add_ai_event,
    commit_import_workspace,
    ensure_profile_visible,
    prepare_import_workspace,
    profile_configuration,
    provider_snapshot,
    save_provider_secret,
    set_school_context,
    transition_job,
    validate_dataset,
    validate_import_workspace,
    validate_provider_profile,
    visible_provider_query,
)
from backend.services.audit import audit, dispatch_local_outbox, enqueue_outbox
from backend.services.idempotency import (
    begin_idempotent_operation,
    complete_idempotent_operation,
)
from backend.services.imports import ensure_batch_grade_scope
from backend.services.job_execution import begin_round
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")
ALLOWED_EXTENSIONS = {
    ".txt",
    ".md",
    ".csv",
    ".xlsx",
    ".docx",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
}
FILE_SIGNATURES = {
    ".pdf": (b"%PDF",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".webp": (b"RIFF",),
    ".xlsx": (b"PK\x03\x04",),
    ".docx": (b"PK\x03\x04",),
}


def _validate_file_content(filename: str, content: bytes) -> None:
    extension = Path(filename).suffix.lower()
    signatures = FILE_SIGNATURES.get(extension)
    if signatures and not any(content.startswith(signature) for signature in signatures):
        raise DomainError("ai.file_signature", f"{filename} 的实际内容与扩展名不一致")
    if extension == ".webp" and content[8:12] != b"WEBP":
        raise DomainError("ai.file_signature", f"{filename} 不是有效的 WebP 图片")
    if extension in {".xlsx", ".docx"}:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                members = archive.infolist()
                total_compressed = sum(max(item.compress_size, 1) for item in members)
                total_uncompressed = sum(item.file_size for item in members)
        except zipfile.BadZipFile as exc:
            raise DomainError("ai.archive_invalid", f"{filename} 无法安全读取") from exc
        if (
            len(members) > 5000
            or total_uncompressed > 200 * 1024 * 1024
            or total_uncompressed / max(total_compressed, 1) > 100
        ):
            raise DomainError("ai.archive_bomb", f"{filename} 解压规模超过安全限制")
    if extension in {".png", ".jpg", ".jpeg", ".webp"}:
        try:
            with Image.open(io.BytesIO(content)) as image:
                if image.width * image.height > 40_000_000:
                    raise DomainError("ai.image_pixels", f"{filename} 图片像素超过限制")
                image.verify()
        except DomainError:
            raise
        except Exception as exc:
            raise DomainError("ai.image_invalid", f"{filename} 不是有效图片") from exc


def _trace_id(request: Request) -> str:
    return str(request.state.trace_id)


def _assert_profile_manager(
    context: AuthContext,
    *,
    scope: str,
    owner_user_id: str | None = None,
) -> None:
    if scope == "school" and context.user.role != "system_admin":
        raise DomainError(
            "ai.school_provider_forbidden",
            "只有系统管理员可以管理学校共享 AI 接入配置",
            status=403,
        )
    if (
        scope == "personal"
        and context.user.role != "system_admin"
        and owner_user_id not in {None, context.user.id}
    ):
        raise DomainError("ai.provider_forbidden", "不能修改其他用户的 AI 接入配置", status=403)


def _get_owned_job(
    db: Session,
    job_id: str,
    context: AuthContext,
) -> AIConversionJob:
    job = db.scalar(
        select(AIConversionJob).where(
            AIConversionJob.id == job_id,
            AIConversionJob.school_id == context.school_id,
        )
    )
    if job is None:
        raise DomainError("ai.job_not_found", "AI 整理任务不存在", status=404)
    if context.user.role != "system_admin" and job.created_by != context.user.id:
        raise DomainError("ai.job_forbidden", "不能访问其他用户的 AI 整理任务", status=403)
    ensure_ai_job_scope(job, context.user)
    return job


def _conversion_view(db: Session, job: AIConversionJob) -> dict[str, Any]:
    assets = list(
        db.scalars(
            select(AIInputAsset)
            .where(AIInputAsset.job_id == job.id)
            .order_by(AIInputAsset.created_at)
        )
    )
    datasets = list(
        db.scalars(
            select(AIConversionDataset)
            .where(AIConversionDataset.job_id == job.id)
            .order_by(AIConversionDataset.created_at)
        )
    )
    clarifications = list(
        db.scalars(
            select(AIClarification)
            .where(AIClarification.job_id == job.id)
            .order_by(AIClarification.created_at)
        )
    )
    return {
        "id": job.id,
        "attempts": job.attempts,
        "recovering": job.recovering,
        "retryable": job.retryable,
        "term_id": job.term_id,
        "provider_profile_id": job.provider_profile_id,
        "provider_snapshot": job.provider_snapshot,
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "consent_required": job.consent_required,
        "cancel_requested": job.cancel_requested,
        "input_tokens": job.input_tokens,
        "output_tokens": job.output_tokens,
        "assumptions": job.assumptions,
        "error": job.error,
        "workspace_id": job.workspace_id,
        "revision": job.revision,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "assets": assets,
        "datasets": datasets,
        "clarifications": clarifications,
    }


def _trigger_conversion(
    background_tasks: BackgroundTasks,
    job: AIConversionJob,
    message: OutboxMessage,
) -> None:
    settings = get_settings()
    if not settings.use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, job.school_id)


@router.get("/ai/provider-presets")
def provider_presets(
    _: AuthContext = Depends(require_permission("ai.convert")),
) -> list[dict[str, Any]]:
    return [
        {
            "kind": preset.kind.value,
            "protocol": preset.protocol.value,
            "name": preset.name,
            "base_url": preset.base_url,
            "models_url": preset.models_url,
            "website_url": preset.website_url,
            "default_headers": preset.default_headers,
        }
        for preset in PROVIDER_PRESETS
    ]


@router.get("/ai/providers", response_model=list[AIProviderView])
def list_ai_providers(
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> list[AIProviderProfile]:
    return list(
        db.scalars(
            visible_provider_query(context.school_id, context.user.id).order_by(
                AIProviderProfile.is_default.desc(),
                AIProviderProfile.created_at,
            )
        )
    )


@router.post("/ai/providers", response_model=AIProviderView)
def create_ai_provider(
    payload: AIProviderCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("ai.provider.personal.manage")),
    db: Session = Depends(get_db),
) -> AIProviderProfile:
    _assert_profile_manager(context, scope=payload.scope)
    validate_provider_profile(
        base_url=payload.base_url,
        models_url=payload.models_url,
        settings=payload.settings,
    )
    owner_id = context.user.id if payload.scope == "personal" else None
    if payload.is_default:
        for item in db.scalars(
            select(AIProviderProfile).where(
                AIProviderProfile.school_id == context.school_id,
                AIProviderProfile.scope == payload.scope,
                AIProviderProfile.owner_user_id == owner_id,
            )
        ):
            item.is_default = False
    profile = AIProviderProfile(
        school_id=context.school_id,
        kind=payload.kind,
        protocol=payload.protocol,
        name=payload.name,
        scope=payload.scope,
        owner_user_id=owner_id,
        base_url=payload.base_url.rstrip("/"),
        models_url=payload.models_url,
        model=payload.model,
        settings=payload.settings,
        is_default=payload.is_default,
        enabled=payload.enabled,
        notes=payload.notes,
        created_by=context.user.id,
        updated_by=context.user.id,
    )
    save_provider_secret(
        profile,
        api_key=payload.api_key,
        custom_headers=payload.custom_headers,
    )
    db.add(profile)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.provider.create",
        entity_type="ai_provider_profile",
        entity_id=profile.id,
        trace_id=_trace_id(request),
        after=provider_snapshot(profile),
    )
    db.commit()
    return profile


@router.patch("/ai/providers/{profile_id}", response_model=AIProviderView)
def update_ai_provider(
    profile_id: str,
    payload: AIProviderPatch,
    request: Request,
    context: AuthContext = Depends(require_permission("ai.provider.personal.manage")),
    db: Session = Depends(get_db),
) -> AIProviderProfile:
    profile = ensure_profile_visible(db, profile_id, context.school_id, context.user.id)
    _assert_profile_manager(context, scope=profile.scope, owner_user_id=profile.owner_user_id)
    if profile.revision != payload.expected_revision:
        raise DomainError("revision.conflict", "配置已被其他操作修改", status=409)
    before = provider_snapshot(profile)
    changes = payload.model_dump(exclude_unset=True)
    changes.pop("expected_revision", None)
    api_key = changes.pop("api_key", None)
    headers = changes.pop("custom_headers", None)
    for field, value in changes.items():
        setattr(profile, field, value)
    validate_provider_profile(
        base_url=profile.base_url,
        models_url=profile.models_url,
        settings=profile.settings,
    )
    if payload.is_default:
        for item in db.scalars(
            select(AIProviderProfile).where(
                AIProviderProfile.school_id == context.school_id,
                AIProviderProfile.scope == profile.scope,
                AIProviderProfile.owner_user_id == profile.owner_user_id,
                AIProviderProfile.id != profile.id,
            )
        ):
            item.is_default = False
    save_provider_secret(profile, api_key=api_key, custom_headers=headers)
    profile.updated_by = context.user.id
    profile.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.provider.update",
        entity_type="ai_provider_profile",
        entity_id=profile.id,
        trace_id=_trace_id(request),
        before=before,
        after=provider_snapshot(profile),
    )
    db.commit()
    return profile


@router.delete("/ai/providers/{profile_id}", status_code=204)
def delete_ai_provider(
    profile_id: str,
    request: Request,
    context: AuthContext = Depends(require_permission("ai.provider.personal.manage")),
    db: Session = Depends(get_db),
) -> None:
    profile = ensure_profile_visible(db, profile_id, context.school_id, context.user.id)
    _assert_profile_manager(context, scope=profile.scope, owner_user_id=profile.owner_user_id)
    used = db.scalar(
        select(func.count(AIConversionJob.id)).where(
            AIConversionJob.provider_profile_id == profile.id
        )
    )
    if used:
        raise DomainError(
            "ai.provider_in_use",
            "该 AI 接入配置已有历史任务，不能删除",
            status=409,
            detail="可以将其停用，历史任务仍会保留可追踪配置。",
        )
    before = provider_snapshot(profile)
    db.delete(profile)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.provider.delete",
        entity_type="ai_provider_profile",
        entity_id=profile.id,
        trace_id=_trace_id(request),
        before=before,
    )
    db.commit()


@router.post(
    "/ai/providers/{profile_id}/discover-models",
    response_model=list[AIModelView],
)
def discover_ai_models(
    profile_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> list[Any]:
    profile = ensure_profile_visible(db, profile_id, context.school_id, context.user.id)
    configuration = profile_configuration(profile)
    models = adapter_for_protocol(configuration.protocol).discover_models(configuration)
    profile.capabilities = {
        "models_discovered": len(models),
        "structured_output_models": [item.id for item in models if item.supports_structured_output],
        "vision_models": [item.id for item in models if item.supports_vision],
        "model_parameters": {item.id: list(item.supported_parameters) for item in models},
    }
    profile.revision += 1
    db.commit()
    return models


@router.post(
    "/ai/providers/{profile_id}/test",
    response_model=AIProviderTestView,
)
def test_ai_provider(
    profile_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    profile = ensure_profile_visible(db, profile_id, context.school_id, context.user.id)
    configuration = profile_configuration(profile)
    return adapter_for_protocol(configuration.protocol).test_connection(configuration)


@router.post("/ai/conversions", response_model=AIConversionView)
async def create_ai_conversion(
    background_tasks: BackgroundTasks,
    request: Request,
    term_id: str = Form(...),
    provider_profile_id: str = Form(...),
    text_input: str = Form(default=""),
    files: list[UploadFile] | None = File(default=None),
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    profile = ensure_profile_visible(db, provider_profile_id, context.school_id, context.user.id)
    term = db.scalar(
        select(Term).where(
            Term.id == term_id,
            Term.school_id == context.school_id,
        )
    )
    if term is None:
        raise DomainError(
            "entity.reference_invalid",
            "学期不存在或属于其他学校",
            status=409,
        )
    if not profile.enabled or not profile.model:
        raise DomainError(
            "ai.provider_incomplete",
            "AI 接入配置尚未启用或未选择模型",
            status=409,
        )
    if not profile.encrypted_api_key:
        raise DomainError("ai.provider_key_missing", "AI 接入配置尚未配置 API Key", status=409)
    settings = get_settings()
    uploads = files or []
    if len(uploads) + (1 if text_input.strip() else 0) == 0:
        raise DomainError("ai.input_required", "请输入文字或上传至少一个文件")
    if len(uploads) > settings.ai_max_files:
        raise DomainError("ai.too_many_files", "上传文件数量超过限制")
    contents: list[tuple[str, str, bytes]] = []
    total_bytes = len(text_input.encode("utf-8"))
    if text_input.strip():
        contents.append(("粘贴文字.txt", "text/plain", text_input.encode("utf-8")))
    for upload in uploads:
        filename = Path(upload.filename or "未命名文件").name
        extension = Path(filename).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise DomainError("ai.file_type", f"不支持的文件类型：{extension}")
        remaining = settings.ai_max_total_bytes - total_bytes
        content = await read_upload_limited(
            upload,
            max_bytes=max(remaining, 0),
            code="ai.files_too_large",
            title="本次上传文件总大小超过限制",
        )
        _validate_file_content(filename, content)
        total_bytes += len(content)
        contents.append((filename, upload.content_type or "application/octet-stream", content))
    if total_bytes > settings.ai_max_total_bytes:
        raise DomainError("ai.files_too_large", "本次上传文件总大小超过限制")
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.conversion.create",
        idempotency_key=idempotency_key,
        payload={
            "term_id": term_id,
            "provider_profile_id": provider_profile_id,
            "text_sha256": hashlib.sha256(text_input.encode("utf-8")).hexdigest(),
            "files": [
                {
                    "filename": filename,
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                for filename, _, content in contents
            ],
        },
        resource_type="ai_conversion_job",
    )
    if not is_new:
        duplicate = (
            db.get(AIConversionJob, idempotency.resource_id) if idempotency.resource_id else None
        )
        if duplicate is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        return _conversion_view(db, _get_owned_job(db, duplicate.id, context))
    job = AIConversionJob(
        school_id=context.school_id,
        term_id=term_id,
        provider_profile_id=profile.id,
        provider_snapshot={
            **provider_snapshot(profile),
            "access_scope": ai_access_snapshot(context.user),
        },
        prompt_version=PROMPT_VERSION,
        schema_version=1,
        created_by=context.user.id,
        idempotency_key=idempotency_key,
    )
    db.add(job)
    db.flush()
    add_ai_event(
        db,
        job,
        "ai.created",
        {"stage": job.stage, "progress": job.progress},
    )
    storage = get_file_storage()
    for index, (filename, media_type, content) in enumerate(contents, start=1):
        storage_path = (
            f"ai-conversions/{context.school_id}/{job.id}/inputs/{index}-{Path(filename).name}"
        )
        storage.put(storage_path, content, media_type)
        db.add(
            AIInputAsset(
                school_id=context.school_id,
                job_id=job.id,
                filename=filename,
                media_type=media_type,
                storage_path=storage_path,
                file_sha256=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
            )
        )
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="ai.convert",
        aggregate_id=job.id,
        payload={"job_id": job.id, "reason": "created"},
    )
    complete_idempotent_operation(idempotency, job.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.conversion.create",
        entity_type="ai_conversion_job",
        entity_id=job.id,
        trace_id=_trace_id(request),
        after={
            "provider": profile.name,
            "model": profile.model,
            "asset_count": len(contents),
            "total_bytes": total_bytes,
        },
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        duplicate = db.scalar(
            select(AIConversionJob).where(
                AIConversionJob.school_id == context.school_id,
                AIConversionJob.created_by == context.user.id,
                AIConversionJob.idempotency_key == idempotency_key,
            )
        )
        if duplicate is None:
            raise
        return _conversion_view(db, duplicate)
    _trigger_conversion(background_tasks, job, message)
    return _conversion_view(db, job)


@router.get("/ai/conversions/{job_id}", response_model=AIConversionView)
def get_ai_conversion(
    job_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _conversion_view(db, _get_owned_job(db, job_id, context))


@router.post("/ai/conversions/{job_id}/consent", response_model=AIConversionView)
def consent_ai_conversion(
    job_id: str,
    payload: AIConsentRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = _get_owned_job(db, job_id, context)
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.conversion.consent",
        idempotency_key=idempotency_key,
        payload={"job_id": job_id, **payload.model_dump(mode="json")},
        resource_type="ai_conversion_job",
    )
    if not is_new:
        return _conversion_view(db, job)
    if not payload.accepted:
        raise DomainError("ai.consent_required", "必须确认数据外发告知后才能继续")
    existing_consent = db.scalar(select(AIConsentRecord.id).where(AIConsentRecord.job_id == job.id))
    if existing_consent:
        return _conversion_view(db, job)
    if job.status != ConversionStatus.AWAITING_CONSENT.value:
        raise DomainError("ai.consent_state", "当前任务不需要外发确认", status=409)
    assets = list(db.scalars(select(AIInputAsset).where(AIInputAsset.job_id == job.id)))
    db.add(
        AIConsentRecord(
            school_id=context.school_id,
            job_id=job.id,
            actor_id=context.user.id,
            provider_name=str(job.provider_snapshot.get("name") or ""),
            model=str(job.provider_snapshot.get("model") or ""),
            asset_hashes=[item.file_sha256 for item in assets],
        )
    )
    begin_round(job)
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="ai.convert",
        aggregate_id=job.id,
        payload={"job_id": job.id, "reason": "consent", "key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, job.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.conversion.consent",
        entity_type="ai_conversion_job",
        entity_id=job.id,
        trace_id=_trace_id(request),
        after={
            "provider": job.provider_snapshot.get("name"),
            "model": job.provider_snapshot.get("model"),
            "asset_hashes": [item.file_sha256 for item in assets],
        },
    )
    transition_job(
        db,
        job,
        ConversionStatus.STRUCTURING,
        stage="已确认外发，等待 AI 整理",
        progress=40,
    )
    db.commit()
    _trigger_conversion(background_tasks, job, message)
    return _conversion_view(db, job)


@router.post("/ai/conversions/{job_id}/answers", response_model=AIConversionView)
def answer_ai_conversion(
    job_id: str,
    payload: AIAnswersRequest,
    background_tasks: BackgroundTasks,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = _get_owned_job(db, job_id, context)
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.conversion.answers",
        idempotency_key=idempotency_key,
        payload={"job_id": job_id, **payload.model_dump(mode="json")},
        resource_type="ai_conversion_job",
    )
    if not is_new:
        return _conversion_view(db, job)
    if job.status != ConversionStatus.NEEDS_CLARIFICATION.value:
        raise DomainError("ai.answers_state", "当前任务不在等待补充信息", status=409)
    clarification_ids = {item.clarification_id for item in payload.answers}
    clarifications = {
        item.id: item
        for item in db.scalars(
            select(AIClarification).where(
                AIClarification.job_id == job.id,
                AIClarification.id.in_(clarification_ids),
            )
        )
    }
    if set(clarifications) != clarification_ids:
        raise DomainError("ai.question_not_found", "部分澄清问题不存在")
    for item in payload.answers:
        clarification = clarifications[item.clarification_id]
        clarification.answer = item.answer
        clarification.status = "answered"
        clarification.answered_by = context.user.id
    required_open = db.scalar(
        select(func.count(AIClarification.id)).where(
            AIClarification.job_id == job.id,
            AIClarification.required.is_(True),
            AIClarification.status == "open",
            AIClarification.id.not_in(clarification_ids),
        )
    )
    if required_open:
        raise DomainError("ai.answers_incomplete", "仍有必须回答的问题未完成")
    begin_round(job)
    transition_job(
        db,
        job,
        ConversionStatus.STRUCTURING,
        stage="已收到补充信息，等待重新整理",
        progress=45,
    )
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="ai.convert",
        aggregate_id=job.id,
        payload={"job_id": job.id, "reason": "answers", "key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, job.id)
    db.commit()
    _trigger_conversion(background_tasks, job, message)
    return _conversion_view(db, job)


@router.post("/ai/conversions/{job_id}/cancel", response_model=AIConversionView)
def cancel_ai_conversion(
    job_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = _get_owned_job(db, job_id, context)
    if job.status in {"completed", "failed", "cancelled"}:
        return _conversion_view(db, job)
    job.cancel_requested = True
    if job.status in {
        ConversionStatus.CREATED.value,
        ConversionStatus.AWAITING_CONSENT.value,
        ConversionStatus.NEEDS_CLARIFICATION.value,
        ConversionStatus.READY_FOR_REVIEW.value,
        ConversionStatus.IMPORTS_PREPARED.value,
    }:
        transition_job(
            db,
            job,
            ConversionStatus.CANCELLED,
            stage="任务已取消",
            progress=job.progress,
        )
    db.commit()
    return _conversion_view(db, job)


@router.patch(
    "/ai/conversions/{job_id}/datasets/{dataset_id}",
    response_model=AIDatasetView,
)
def update_ai_dataset(
    job_id: str,
    dataset_id: str,
    payload: AIDatasetPatch,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> AIConversionDataset:
    job = _get_owned_job(db, job_id, context)
    if job.status not in {
        ConversionStatus.NEEDS_CLARIFICATION.value,
        ConversionStatus.READY_FOR_REVIEW.value,
    }:
        raise DomainError("ai.dataset_state", "当前任务不能修改数据草稿", status=409)
    dataset = db.scalar(
        select(AIConversionDataset).where(
            AIConversionDataset.id == dataset_id,
            AIConversionDataset.job_id == job.id,
        )
    )
    if dataset is None:
        raise DomainError("ai.dataset_not_found", "AI 数据集不存在", status=404)
    if dataset.revision != payload.expected_revision:
        raise DomainError("revision.conflict", "数据草稿已被其他操作修改", status=409)
    dataset.rows = [{"__row__": index + 2, **row} for index, row in enumerate(payload.rows)]
    dataset.validation_summary = validate_dataset(dataset)
    dataset.revision += 1
    if dataset.validation_summary["errors"] == 0:
        required_open = db.scalar(
            select(func.count(AIClarification.id)).where(
                AIClarification.job_id == job.id,
                AIClarification.required.is_(True),
                AIClarification.status == "open",
            )
        )
        all_datasets = list(
            db.scalars(select(AIConversionDataset).where(AIConversionDataset.job_id == job.id))
        )
        if not required_open and all(
            int(item.validation_summary.get("errors") or 0) == 0 for item in all_datasets
        ):
            job.status = ConversionStatus.READY_FOR_REVIEW.value
            job.stage = "标准数据草稿已修正"
            job.progress = 100
    db.commit()
    return dataset


@router.post(
    "/ai/conversions/{job_id}/prepare-imports",
    response_model=ImportWorkspaceView,
)
def prepare_ai_imports(
    job_id: str,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> ImportWorkspace:
    job = _get_owned_job(db, job_id, context)
    workspace = prepare_import_workspace(db, job, context.user.id)
    _ensure_workspace_grade_access(db, workspace, context)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.conversion.prepare_imports",
        entity_type="import_workspace",
        entity_id=workspace.id,
        trace_id=_trace_id(request),
        after={"idempotency_key": idempotency_key, **workspace.summary},
    )
    db.commit()
    return workspace


@router.get("/ai/conversions/{job_id}/artifacts/{dataset_id}")
def download_ai_artifact(
    job_id: str,
    dataset_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    job = _get_owned_job(db, job_id, context)
    dataset = db.scalar(
        select(AIConversionDataset).where(
            AIConversionDataset.id == dataset_id,
            AIConversionDataset.job_id == job.id,
        )
    )
    if dataset is None or not dataset.artifact_path:
        raise DomainError("ai.artifact_not_ready", "标准文件尚未生成", status=409)
    content = get_file_storage().get(dataset.artifact_path)
    filename = f"{dataset.import_type}-AI整理.xlsx"
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/ai/conversions/{job_id}/events")
async def ai_conversion_events(
    job_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    _get_owned_job(db, job_id, context)

    async def stream() -> AsyncIterator[str]:
        last_sequence = 0
        while True:
            with SessionLocal() as event_db:
                set_school_context(event_db, context.school_id)
                if not stream_authorized(event_db, context, "ai.convert"):
                    return
                events = list(
                    event_db.scalars(
                        select(AIJobEvent)
                        .where(
                            AIJobEvent.job_id == job_id,
                            AIJobEvent.school_id == context.school_id,
                            AIJobEvent.sequence > last_sequence,
                        )
                        .order_by(AIJobEvent.sequence)
                    )
                )
                for event in events:
                    last_sequence = event.sequence
                    yield (
                        f"id: {event.sequence}\n"
                        f"event: {event.event_type}\n"
                        f"data: {json.dumps(event.payload, ensure_ascii=False)}\n\n"
                    )
                current = event_db.get(AIConversionJob, job_id)
                if current and current.status in {"completed", "failed", "cancelled"}:
                    break
            await asyncio.sleep(0.75)

    return StreamingResponse(stream(), media_type="text/event-stream")


def _get_workspace(db: Session, workspace_id: str, context: AuthContext) -> ImportWorkspace:
    workspace = db.scalar(
        select(ImportWorkspace).where(
            ImportWorkspace.id == workspace_id,
            ImportWorkspace.school_id == context.school_id,
        )
    )
    if workspace is None:
        raise DomainError("import_workspace.not_found", "导入工作区不存在", status=404)
    if context.user.role != "system_admin" and workspace.created_by != context.user.id:
        raise DomainError("import_workspace.forbidden", "不能访问其他用户的导入工作区", status=403)
    return workspace


def _ensure_workspace_grade_access(
    db: Session,
    workspace: ImportWorkspace,
    context: AuthContext,
) -> None:
    if context.user.role != "grade_scheduler":
        return
    batches = list(
        db.scalars(
            select(ImportBatch).where(
                ImportBatch.school_id == context.school_id,
                ImportBatch.id.in_(workspace.batch_ids),
            )
        )
    )
    if len(batches) != len(set(workspace.batch_ids)):
        raise DomainError(
            "entity.reference_invalid",
            "导入工作区包含不存在或跨学校的批次",
            status=409,
        )
    for batch in batches:
        ensure_batch_grade_scope(db, batch, set(context.user.grade_scope))


@router.post(
    "/import-workspaces/{workspace_id}/validate",
    response_model=ImportWorkspaceView,
)
def validate_workspace(
    workspace_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> ImportWorkspace:
    workspace = _get_workspace(db, workspace_id, context)
    _ensure_workspace_grade_access(db, workspace, context)
    validate_import_workspace(db, workspace)
    db.commit()
    return workspace


@router.post(
    "/import-workspaces/{workspace_id}/commit",
    response_model=ImportWorkspaceView,
)
def commit_workspace(
    workspace_id: str,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> ImportWorkspace:
    workspace = _get_workspace(db, workspace_id, context)
    _ensure_workspace_grade_access(db, workspace, context)
    commit_import_workspace(db, workspace, context.user.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="import_workspace.commit",
        entity_type="import_workspace",
        entity_id=workspace.id,
        trace_id=_trace_id(request),
        after={"idempotency_key": idempotency_key, **workspace.summary},
    )
    db.commit()
    return workspace
