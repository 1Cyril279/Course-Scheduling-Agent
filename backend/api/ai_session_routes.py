from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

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
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.ai_routes import ALLOWED_EXTENSIONS, _validate_file_content
from backend.api.schemas import (
    AIConsentRequest,
    AIIntakeConfirmRequest,
    AIIntakeDraftPatch,
    AIIntakeMessageRequest,
    AIIntakeSessionView,
)
from backend.api.security import (
    AuthContext,
    ensure_grade_access,
    has_permission,
    require_permission,
)
from backend.api.uploads import read_upload_limited
from backend.infrastructure.database import get_db
from backend.infrastructure.file_storage import get_file_storage
from backend.infrastructure.models import (
    AdminClass,
    AIConsentRecord,
    AIConversationMessage,
    AIConversionJob,
    AIInputAsset,
    CoursePriorityScheme,
    ScheduleJob,
    ScheduleVersion,
    TeachingClass,
    Term,
)
from backend.services.ai_access import ai_access_snapshot, ensure_ai_job_scope
from backend.services.ai_intake import (
    _contains_sensitive,
    ensure_profile_visible,
    provider_snapshot,
)
from backend.services.ai_session import (
    INTAKE_PROMPT_VERSION,
    _message,
    confirm_intake_session,
    intake_schedule_dates,
    intake_schedule_scope,
    preflight_intake_plan,
)
from backend.services.audit import audit, dispatch_local_outbox, enqueue_outbox
from backend.services.idempotency import (
    begin_idempotent_operation,
    complete_idempotent_operation,
)
from backend.services.job_execution import begin_round
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


def _owned_session(
    db: Session,
    session_id: str,
    context: AuthContext,
    *,
    lock: bool = False,
) -> AIConversionJob:
    query = select(AIConversionJob).where(
        AIConversionJob.id == session_id,
        AIConversionJob.school_id == context.school_id,
        AIConversionJob.mode == "intake_session",
    )
    if lock:
        query = query.with_for_update()
    job = db.scalar(query)
    if job is None:
        raise DomainError("ai.intake_not_found", "AI 排课会话不存在", status=404)
    if context.user.role != "system_admin" and job.created_by != context.user.id:
        raise DomainError("ai.intake_forbidden", "不能访问其他用户的 AI 会话", status=403)
    ensure_ai_job_scope(job, context.user)
    return job


def _session_view(db: Session, job: AIConversionJob) -> dict[str, Any]:
    messages = list(
        db.scalars(
            select(AIConversationMessage)
            .where(AIConversationMessage.job_id == job.id)
            .order_by(AIConversationMessage.created_at)
        )
    )
    status = job.status
    stage = job.stage
    progress = job.progress
    result_version_id = None
    error = job.error
    if job.schedule_job_id:
        schedule_job = db.get(ScheduleJob, job.schedule_job_id)
        if schedule_job:
            result_version_id = (job.compiled_plan or {}).get(
                "active_version_id"
            ) or schedule_job.result_version_id
            if schedule_job.status == "completed" and job.status == "scheduling":
                version = db.get(ScheduleVersion, result_version_id) if result_version_id else None
                if schedule_job.feasible and version and version.state == "draft":
                    status = "completed"
                    stage = "草稿课表已生成"
                    progress = 100
                else:
                    status = "failed"
                    stage = "自动排课未生成草稿"
            elif schedule_job.status in {"failed", "cancelled"} and job.status == "scheduling":
                status = "failed"
                stage = "自动排课未完成"
                progress = schedule_job.progress
                error = schedule_job.error
    return {
        "id": job.id,
        "attempts": job.attempts,
        "recovering": job.recovering,
        "retryable": job.retryable,
        "term_id": job.term_id,
        "provider_profile_id": job.provider_profile_id,
        "provider_snapshot": job.provider_snapshot,
        "status": status,
        "stage": stage,
        "progress": progress,
        "consent_required": job.consent_required,
        "semantic_draft": job.semantic_draft or {},
        "compiled_plan": job.compiled_plan or {},
        "findings": job.findings or [],
        "current_question": job.current_question,
        "questions": (job.compiled_plan or {}).get("questions", []),
        "schedule_plan_id": job.schedule_plan_id,
        "schedule_job_id": job.schedule_job_id,
        "result_version_id": result_version_id,
        "error": error,
        "input_tokens": job.input_tokens,
        "output_tokens": job.output_tokens,
        "revision": job.revision,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "messages": messages,
    }


def _validate_intake_scope(
    db: Session,
    context: AuthContext,
    job: AIConversionJob,
    plan_data: dict[str, Any],
    schedule_scope: dict[str, Any],
) -> None:
    scope_type = schedule_scope.get("type")
    raw_grades = schedule_scope.get("grades", [])
    raw_class_names = schedule_scope.get("class_names", [])
    if (
        not isinstance(scope_type, str)
        or scope_type not in {"all", "grade", "class"}
        or not isinstance(raw_grades, list)
        or any(not isinstance(grade, str) for grade in raw_grades)
        or not isinstance(raw_class_names, list)
        or any(not isinstance(name, str) for name in raw_class_names)
    ):
        raise DomainError("schedule.scope_invalid", "排课范围格式或类型无效", status=409)

    grades = set(raw_grades)
    class_names = set(raw_class_names)
    if scope_type == "all" and (grades or class_names):
        raise DomainError("schedule.scope_invalid", "全校排课范围不能再指定年级或班级", status=409)
    if scope_type == "grade" and not grades:
        raise DomainError("schedule.scope_invalid", "年级排课范围不能为空", status=409)
    if scope_type == "class" and not class_names:
        raise DomainError("schedule.scope_invalid", "班级排课范围不能为空", status=409)
    if context.user.role == "grade_scheduler":
        allowed_grades = set(context.user.grade_scope)
        if scope_type == "all":
            ensure_grade_access(context, None)
        if scope_type == "grade" and not grades.issubset(allowed_grades):
            ensure_grade_access(context, next(iter(grades - allowed_grades), None))

    grades_by_class: dict[str, set[str]] = {}
    for row in plan_data.get("classes", []):
        if row.get("name") and row.get("grade"):
            grades_by_class.setdefault(str(row["name"]), set()).add(str(row["grade"]))
    known_grades = {grade for values in grades_by_class.values() for grade in values}
    for admin_class in db.scalars(
        select(AdminClass).where(
            AdminClass.school_id == job.school_id,
            AdminClass.term_id == job.term_id,
        )
    ):
        grades_by_class.setdefault(admin_class.name, set()).add(admin_class.grade)
        known_grades.add(admin_class.grade)
    for teaching_class in db.scalars(
        select(TeachingClass).where(
            TeachingClass.school_id == job.school_id,
            TeachingClass.term_id == job.term_id,
        )
    ):
        grades_by_class.setdefault(teaching_class.name, set()).add(teaching_class.grade)
        known_grades.add(teaching_class.grade)

    if not grades.issubset(known_grades):
        raise DomainError(
            "entity.reference_invalid",
            "排课范围包含当前学期不存在的年级",
            status=409,
        )
    if not class_names.issubset(grades_by_class):
        raise DomainError(
            "entity.reference_invalid",
            "排课范围包含当前学期不存在的班级",
            status=409,
        )
    class_grades = {grade for class_name in class_names for grade in grades_by_class[class_name]}
    if grades and class_grades and not class_grades.issubset(grades):
        raise DomainError(
            "entity.reference_invalid",
            "所选班级不属于指定年级范围",
            status=409,
        )

    term = db.scalar(select(Term).where(Term.id == job.term_id, Term.school_id == job.school_id))
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    intake_schedule_dates(schedule_scope, term)

    if context.user.role == "grade_scheduler" and scope_type == "class":
        requested_grades = grades or class_grades
        allowed_grades = set(context.user.grade_scope)
        if not requested_grades or not requested_grades.issubset(allowed_grades):
            denied_grade = next(iter(requested_grades - allowed_grades), None)
            ensure_grade_access(context, denied_grade)


def _queue_analysis(
    db: Session,
    background_tasks: BackgroundTasks,
    job: AIConversionJob,
    reason: str,
) -> None:
    message = enqueue_outbox(
        db,
        school_id=job.school_id,
        topic="ai.intake",
        aggregate_id=job.id,
        payload={"job_id": job.id, "reason": reason},
    )
    db.flush()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, job.school_id)


@router.post("/ai/intake-sessions", response_model=AIIntakeSessionView)
async def create_intake_session(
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
    term = db.scalar(select(Term).where(Term.id == term_id, Term.school_id == context.school_id))
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    if not profile.enabled or not profile.model or not profile.encrypted_api_key:
        raise DomainError("ai.provider_incomplete", "AI 接入配置不完整", status=409)
    uploads = files or []
    if not text_input.strip() and not uploads:
        raise DomainError("ai.input_required", "请输入文字或上传至少一个文件")
    settings = get_settings()
    if len(uploads) > settings.ai_max_files:
        raise DomainError("ai.too_many_files", "上传文件数量超过限制")
    contents: list[tuple[str, str, bytes]] = []
    total_bytes = len(text_input.encode())
    for upload in uploads:
        filename = Path(upload.filename or "未命名文件").name
        if Path(filename).suffix.lower() not in ALLOWED_EXTENSIONS:
            raise DomainError("ai.file_type", f"不支持的文件类型：{filename}")
        content = await read_upload_limited(
            upload,
            max_bytes=max(settings.ai_max_total_bytes - total_bytes, 0),
            code="ai.files_too_large",
            title="本次上传文件总大小超过限制",
        )
        _validate_file_content(filename, content)
        total_bytes += len(content)
        contents.append((filename, upload.content_type or "application/octet-stream", content))
    if total_bytes > settings.ai_max_total_bytes:
        raise DomainError("ai.files_too_large", "本次上传文件总大小超过限制")
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.intake.create",
        idempotency_key=idempotency_key,
        payload={
            "term_id": term_id,
            "provider_profile_id": provider_profile_id,
            "text_sha256": hashlib.sha256(text_input.encode()).hexdigest(),
            "files": [
                {"filename": name, "sha256": hashlib.sha256(content).hexdigest()}
                for name, _, content in contents
            ],
        },
        resource_type="ai_conversion_job",
    )
    if not is_new and operation.resource_id:
        return _session_view(db, _owned_session(db, operation.resource_id, context))
    job = AIConversionJob(
        school_id=context.school_id,
        term_id=term_id,
        provider_profile_id=profile.id,
        provider_snapshot={
            **provider_snapshot(profile),
            "access_scope": ai_access_snapshot(context.user),
        },
        status="analyzing",
        stage="正在理解排课资料",
        progress=10,
        prompt_version=INTAKE_PROMPT_VERSION,
        schema_version=4,
        mode="intake_session",
        created_by=context.user.id,
        idempotency_key=idempotency_key,
    )
    db.add(job)
    db.flush()
    if text_input.strip():
        _message(
            db,
            job,
            role="user",
            content=text_input.strip(),
            kind="source",
            contains_sensitive=_contains_sensitive(text_input),
        )
    storage = get_file_storage()
    for index, (filename, media_type, content) in enumerate(contents, start=1):
        path = f"ai-conversions/{job.school_id}/{job.id}/inputs/{index}-{filename}"
        storage.put(path, content, media_type)
        db.add(
            AIInputAsset(
                school_id=job.school_id,
                job_id=job.id,
                filename=filename,
                media_type=media_type,
                storage_path=path,
                file_sha256=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
            )
        )
    _queue_analysis(db, background_tasks, job, "created")
    complete_idempotent_operation(operation, job.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="ai.intake.create",
        entity_type="ai_conversion_job",
        entity_id=job.id,
        trace_id=str(request.state.trace_id),
        after={"provider": profile.name, "model": profile.model},
    )
    db.commit()
    return _session_view(db, job)


@router.get("/ai/intake-sessions/{session_id}", response_model=AIIntakeSessionView)
def get_intake_session(
    session_id: str,
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _session_view(db, _owned_session(db, session_id, context))


@router.post(
    "/ai/intake-sessions/{session_id}/messages",
    response_model=AIIntakeSessionView,
)
def add_intake_message(
    session_id: str,
    payload: AIIntakeMessageRequest,
    background_tasks: BackgroundTasks,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.intake.message",
        idempotency_key=idempotency_key,
        payload={"session_id": session_id, **payload.model_dump()},
        resource_type="ai_conversion_job",
    )
    job = _owned_session(db, session_id, context, lock=True)
    if not is_new:
        return _session_view(db, job)
    if job.revision != payload.expected_revision:
        raise DomainError("revision.conflict", "会话已更新，请刷新后重试", status=409)
    if job.status == "scheduling" and job.schedule_job_id:
        scheduling = db.get(ScheduleJob, job.schedule_job_id)
        if scheduling and scheduling.status in {"completed", "failed", "cancelled"}:
            result = (
                db.get(ScheduleVersion, scheduling.result_version_id)
                if scheduling.result_version_id
                else None
            )
            job.status = (
                "completed"
                if scheduling.feasible and result and result.state == "draft"
                else "failed"
            )
    if job.status in {"analyzing", "structuring", "scheduling", "awaiting_consent"}:
        raise DomainError("ai.intake_busy", "当前会话暂时不能追加消息", status=409)
    available_questions = {item["id"] for item in (job.compiled_plan or {}).get("questions", [])}
    if set(payload.question_ids) != available_questions:
        raise DomainError("ai.question_stale", "问题已变化，请刷新会话后回答", status=409)
    _message(
        db,
        job,
        role="user",
        content=payload.content.strip(),
        kind="answer" if job.current_question else "message",
        contains_sensitive=_contains_sensitive(payload.content),
        metadata={
            "question_ids": payload.question_ids,
            "question_code": job.current_question.get("code") if job.current_question else None,
        },
    )
    begin_round(job)
    job.status = "analyzing"
    job.stage = "正在理解补充信息"
    job.progress = 35
    job.current_question = None
    job.schema_version = 4
    job.error = None
    job.revision += 1
    _queue_analysis(db, background_tasks, job, "message")
    complete_idempotent_operation(operation, job.id)
    db.commit()
    return _session_view(db, job)


@router.post(
    "/ai/intake-sessions/{session_id}/consent",
    response_model=AIIntakeSessionView,
)
def consent_intake_session(
    session_id: str,
    payload: AIConsentRequest,
    background_tasks: BackgroundTasks,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not payload.accepted:
        raise DomainError("ai.consent_required", "必须确认数据外发范围后才能继续")
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.intake.consent",
        idempotency_key=idempotency_key,
        payload={"session_id": session_id, "accepted": True},
        resource_type="ai_conversion_job",
    )
    job = _owned_session(db, session_id, context, lock=True)
    if not is_new:
        return _session_view(db, job)
    if job.status != "awaiting_consent":
        raise DomainError("ai.consent_state", "当前会话不需要外发确认", status=409)
    sensitive_hashes = {
        item.content_sha256
        for item in db.scalars(
            select(AIConversationMessage).where(
                AIConversationMessage.job_id == job.id,
                AIConversationMessage.contains_sensitive.is_(True),
            )
        )
    } | {
        item.file_sha256
        for item in db.scalars(
            select(AIInputAsset).where(
                AIInputAsset.job_id == job.id,
                AIInputAsset.contains_sensitive.is_(True),
            )
        )
    }
    consent = db.scalar(select(AIConsentRecord).where(AIConsentRecord.job_id == job.id))
    if consent is None:
        consent = AIConsentRecord(
            school_id=job.school_id,
            job_id=job.id,
            actor_id=context.user.id,
            provider_name=str(job.provider_snapshot.get("name") or ""),
            model=str(job.provider_snapshot.get("model") or ""),
            asset_hashes=sorted(sensitive_hashes),
        )
        db.add(consent)
    else:
        consent.asset_hashes = sorted({*consent.asset_hashes, *sensitive_hashes})
    begin_round(job)
    job.status = "analyzing"
    job.stage = "已确认外发，正在理解资料"
    job.progress = 30
    job.consent_required = False
    job.revision += 1
    _queue_analysis(db, background_tasks, job, "consent")
    complete_idempotent_operation(operation, job.id)
    db.commit()
    return _session_view(db, job)


@router.post(
    "/ai/intake-sessions/{session_id}/confirm",
    response_model=AIIntakeSessionView,
)
def confirm_intake(
    session_id: str,
    payload: AIIntakeConfirmRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # Ordinary scheduling permission does not grant access to AI history.
    # Check current AI access before both new operations and cached replay.
    if not has_permission(context, "ai.convert"):
        raise DomainError("auth.forbidden", "没有 AI 资料整理权限", status=403)
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.intake.confirm",
        idempotency_key=idempotency_key,
        payload={"session_id": session_id, **payload.model_dump()},
        resource_type="schedule_job",
    )
    job = _owned_session(db, session_id, context, lock=True)
    if not is_new:
        return _session_view(db, job)
    if job.revision != payload.expected_revision:
        raise DomainError("revision.conflict", "会话已更新，请刷新后重试", status=409)
    if job.status == "ready_for_action":
        from backend.services.conversation_actions import execute_action

        pending = (job.compiled_plan or {}).get("pending_action")
        if not pending:
            raise DomainError("ai.action_missing", "没有待确认的课表操作", status=409)
        permission = (
            "schedule.publish"
            if pending["action"] == "publish"
            else "schedule.run"
            if pending["action"] == "replan"
            else "schedule.edit"
        )
        if not has_permission(context, permission):
            raise DomainError("auth.forbidden", "没有执行此操作的权限", status=403)
        from backend.api.route_access import _require_version_access, _version_fully_visible

        _require_version_access(db, context, pending["version_id"])
        if context.user.role == "grade_scheduler" and not _version_fully_visible(
            db, context, pending["version_id"]
        ):
            raise DomainError("auth.grade_forbidden", "操作包含权限范围外课程", status=403)
        if pending["action"] == "replan":
            if payload.base_revision != pending[
                "version_revision"
            ] or payload.base_version_id not in {None, pending["version_id"]}:
                raise DomainError("ai.action_stale", "基础课表已变化，请重新预览", status=409)
            pending = {
                **pending,
                "payload": {
                    **pending.get("payload", {}),
                    "preservation_mode": payload.preservation_mode,
                },
            }
        result = execute_action(db, job, pending, context.user.id)
        plan_action = dict(job.compiled_plan)
        plan_action["pending_action"] = None
        if result.get("schedule_job_id"):
            plan_action.pop("active_version_id", None)
        else:
            plan_action["active_version_id"] = result["version_id"]
        job.compiled_plan = plan_action
        job.status = "scheduling" if result.get("schedule_job_id") else "completed"
        job.revision += 1
        _message(
            db,
            job,
            role="assistant",
            content="已启动自动重排。"
            if result.get("schedule_job_id")
            else "已发布课表。"
            if result["published"]
            else "已应用修改，可继续查询、调课或撤销。",
            kind="action_result",
        )
        complete_idempotent_operation(operation, job.id)
        db.commit()
        if result.get("outbox_id") and not get_settings().use_celery:
            background_tasks.add_task(dispatch_local_outbox, result["outbox_id"], context.school_id)
        return _session_view(db, job)
    for row in (job.compiled_plan or {}).get("classes", []):
        ensure_grade_access(context, row.get("grade"))
    for grade in ((job.compiled_plan or {}).get("grouping_policy") or {}).get("grades", []):
        ensure_grade_access(context, grade)
    conversation_scope = (job.compiled_plan or {}).get("schedule_scope") or {}
    for grade in conversation_scope.get("grades", []):
        ensure_grade_access(context, grade)
    if conversation_scope.get("class_names"):
        scoped_classes = db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == job.school_id,
                AdminClass.term_id == job.term_id,
                AdminClass.name.in_(conversation_scope["class_names"]),
            )
        )
        for scoped_class in scoped_classes:
            ensure_grade_access(context, scoped_class.grade)
    if (job.compiled_plan or {}).get(
        "course_priority_scheme"
    ) and not payload.confirm_shared_priority:
        raise DomainError(
            "ai.priority_confirmation_required", "修改全校课程重要性方案需要单独确认", status=409
        )
    if (job.compiled_plan or {}).get("course_priority_scheme") and (
        not has_permission(context, "data.manage") or context.user.role == "grade_scheduler"
    ):
        raise DomainError("auth.forbidden", "无权修改全校课程重要性方案", status=403)
    final_scope = intake_schedule_scope(job.compiled_plan or {}, payload.scope)
    _validate_intake_scope(db, context, job, job.compiled_plan or {}, final_scope)
    if payload.base_version_id:
        from backend.api.route_access import _require_version_access, _version_fully_visible

        _require_version_access(db, context, payload.base_version_id)
        if not _version_fully_visible(db, context, payload.base_version_id):
            raise DomainError("auth.grade_forbidden", "基础课表包含权限范围外班级", status=403)
    shared_priority = (job.compiled_plan or {}).get("course_priority_scheme")
    current_scheme = (
        db.scalar(
            select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == job.school_id)
        )
        if shared_priority
        else None
    )
    priority_before = (
        {"tiers": current_scheme.tiers, "revision": current_scheme.revision}
        if current_scheme
        else None
    )
    schedule_job, outbox = confirm_intake_session(
        db,
        job,
        actor_id=context.user.id,
        scope=payload.scope,
        profile=payload.profile,
        base_version_id=payload.base_version_id,
        base_revision=payload.base_revision,
        preservation_mode=payload.preservation_mode,
    )
    if shared_priority:
        changed_scheme = db.scalar(
            select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == job.school_id)
        )
        audit(
            db,
            school_id=job.school_id,
            actor_id=context.user.id,
            action="course_priority_scheme.update",
            entity_type="course_priority_scheme",
            entity_id=changed_scheme.id if changed_scheme else None,
            trace_id=str(request.state.trace_id),
            before=priority_before,
            after={"tiers": changed_scheme.tiers, "revision": changed_scheme.revision}
            if changed_scheme
            else None,
        )
    complete_idempotent_operation(operation, schedule_job.id)
    db.commit()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, outbox.id, context.school_id)
    return _session_view(db, job)


@router.put("/ai/intake-sessions/{session_id}/draft", response_model=AIIntakeSessionView)
def edit_intake_draft(
    session_id: str,
    payload: AIIntakeDraftPatch,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from backend.modules.ai_intake.adapters.openai_compatible import _schema_errors
    from backend.modules.ai_intake.semantic import semantic_json_schema
    from backend.services.ai_session import compile_semantic, context_digest
    from backend.services.dialogue import digest, question_queue

    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="ai.intake.edit",
        idempotency_key=idempotency_key,
        payload={"session_id": session_id, **payload.model_dump()},
        resource_type="ai_conversion_job",
    )
    job = _owned_session(db, session_id, context, lock=True)
    if not is_new:
        return _session_view(db, job)
    if (
        job.status not in {"awaiting_answer", "ready_for_confirmation", "failed"}
        or job.schedule_job_id
    ):
        raise DomainError("ai.intake_busy", "当前状态不能编辑资料草稿", status=409)
    if job.revision != payload.expected_revision:
        raise DomainError("revision.conflict", "草稿已变化", status=409)
    from backend.modules.ai_intake.semantic import upgrade_semantic_draft

    submitted_draft = (
        upgrade_semantic_draft(payload.semantic_draft)
        if payload.semantic_draft.get("schema_version") == 3
        else payload.semantic_draft
    )
    from backend.modules.ai_intake.normalization import normalize_semantic

    submitted_draft = normalize_semantic(submitted_draft)
    errors = _schema_errors(submitted_draft, semantic_json_schema())
    if errors:
        raise DomainError("ai.draft_invalid", "草稿结构不合法", detail="；".join(errors[:5]))
    draft = {
        **{key: value for key, value in (job.semantic_draft or {}).items() if key.startswith("_")},
        **submitted_draft,
    }
    draft["_revision"] = int(draft.get("_revision", 0)) + 1
    plan, findings, _ = compile_semantic(db, job, draft)
    plan["context_digest"] = context_digest(db, job)
    if not findings:
        findings.extend(preflight_intake_plan(db, job, plan))
    questions, tracking = question_queue(findings, {}, digest(draft))
    plan.update(
        questions=questions,
        question_tracking=tracking,
        changes=[{"source": "manual_edit", "state": "proposed"}],
        evidence=submitted_draft.get("evidence", []),
    )
    job.semantic_draft = draft
    job.compiled_plan = plan
    job.findings = findings
    job.current_question = questions[0] if questions else None
    job.schema_version = 4
    job.revision += 1
    job.status = "awaiting_answer" if questions else "ready_for_confirmation"
    _message(db, job, role="user", content="已编辑资料草稿并重新检查。", kind="manual_edit")
    complete_idempotent_operation(operation, job.id)
    db.commit()
    return _session_view(db, job)
