from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Request,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.academic_routes import _require_scoped_object
from backend.api.route_access import trace_id
from backend.api.schemas import (
    EntityPatch,
    ImportMappingRequest,
    ImportSummary,
    ReadinessResponse,
    RuleCatalogItemView,
    RuleCreate,
    RuleView,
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
    CourseRequirement,
    ImportBatch,
    ImportIssue,
    Period,
    RuleRecord,
    Teacher,
    TeachingClass,
    Term,
)
from backend.modules.imports.domain import IMPORT_SCHEMA_REGISTRY
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.services.audit import audit
from backend.services.idempotency import (
    begin_idempotent_operation,
    complete_idempotent_operation,
)
from backend.services.imports import (
    auto_mapping,
    commit_batch,
    ensure_batch_grade_scope,
    mapped_rows,
    validate_batch,
)
from backend.services.precheck import calculate_readiness
from backend.services.tabular import CSV_SUFFIXES, parse_tabular, suffix_of
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


@router.get("/rules", response_model=list[RuleView])
def list_rules(
    term_id: str,
    context: AuthContext = Depends(require_permission("rules.manage")),
    db: Session = Depends(get_db),
) -> list[RuleRecord]:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能访问规则配置", status=403)
    rules = list(
        db.scalars(
            select(RuleRecord).where(
                RuleRecord.school_id == context.school_id,
                RuleRecord.term_id == term_id,
            )
        )
    )
    if context.user.role != "grade_scheduler":
        return rules
    allowed = set(context.user.grade_scope)
    return [
        rule
        for rule in rules
        if (
            rule.scope.get("grade")
            or (rule.scope.get("value") if rule.scope.get("type") == "grade" else None)
        )
        in allowed
    ]


@router.get("/rule-catalog", response_model=list[RuleCatalogItemView])
def rule_catalog(
    _: AuthContext = Depends(require_permission("rules.manage")),
) -> list[dict[str, Any]]:
    return RuleRegistry.default().catalog()


def _validate_rule_access_and_dates(
    db: Session,
    context: AuthContext,
    term: Any,
    scope: dict[str, Any],
    parameters: dict[str, Any],
    effective_from: Any,
    effective_to: Any,
) -> None:
    scoped_grade = scope.get("grade") or (
        scope.get("value") if scope.get("type") == "grade" else None
    )
    ensure_grade_access(context, scoped_grade)
    if effective_from and effective_to and effective_to < effective_from:
        raise DomainError("rule.invalid_dates", "规则结束日期不能早于开始日期")
    if effective_from and effective_from < term.starts_on:
        raise DomainError("rule.invalid_dates", "规则生效日期不能早于学期开始日期")
    if effective_to and effective_to > term.ends_on:
        raise DomainError("rule.invalid_dates", "规则结束日期不能晚于学期结束日期")
    periods = list(
        db.scalars(
            select(Period).where(
                Period.school_id == context.school_id,
                Period.term_id == term.id,
            )
        )
    )
    valid_slots = {
        key
        for day in term.teaching_days
        for period in periods
        for key in (
            f"{day}:{period.id}",
            f"{day}:{period.sequence}",
        )
    }
    referenced_slots = {str(item) for item in parameters.get("slots", [])}
    if parameters.get("slot"):
        referenced_slots.add(str(parameters["slot"]))
    invalid_slots = sorted(referenced_slots - valid_slots)
    if invalid_slots:
        raise DomainError(
            "rule.invalid_slot",
            "规则引用了当前学期不存在的节次",
            status=409,
            detail="、".join(invalid_slots),
        )
    requirement_ids = {str(item) for item in scope.get("requirement_ids", [])} | {
        str(item) for item in parameters.get("requirement_ids", [])
    }
    for key in ("before_requirement_id", "after_requirement_id"):
        if parameters.get(key):
            requirement_ids.add(str(parameters[key]))
    requirements = {
        item.id: item
        for item in db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == context.school_id,
                CourseRequirement.term_id == term.id,
                CourseRequirement.id.in_(requirement_ids),
            )
        )
    }
    if set(requirements) != requirement_ids:
        raise DomainError(
            "entity.reference_invalid",
            "规则引用了其他学校、其他学期或不存在的课程要求",
            status=409,
        )
    for requirement in requirements.values():
        target_model = AdminClass if requirement.target_type == "admin_class" else TeachingClass
        target = db.get(target_model, requirement.target_id)
        ensure_grade_access(context, getattr(target, "grade", None))

    teacher_ids = {str(item) for item in scope.get("teacher_ids", [])}
    known_teachers = set(
        db.scalars(
            select(Teacher.id).where(
                Teacher.school_id == context.school_id,
                Teacher.id.in_(teacher_ids),
            )
        )
    )
    if known_teachers != teacher_ids:
        raise DomainError(
            "entity.reference_invalid",
            "规则引用了其他学校或不存在的教师",
            status=409,
        )

    target_ids = {str(item) for item in scope.get("target_ids", [])}
    admin_targets = {
        item.id: item
        for item in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == context.school_id,
                AdminClass.term_id == term.id,
                AdminClass.id.in_(target_ids),
            )
        )
    }
    teaching_targets = {
        item.id: item
        for item in db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == context.school_id,
                TeachingClass.term_id == term.id,
                TeachingClass.id.in_(target_ids),
            )
        )
    }
    if set(admin_targets) | set(teaching_targets) != target_ids:
        raise DomainError(
            "entity.reference_invalid",
            "规则引用了其他学校、其他学期或不存在的班级",
            status=409,
        )
    for target in admin_targets.values():
        ensure_grade_access(context, target.grade)
    for target in teaching_targets.values():
        ensure_grade_access(context, target.grade)


def _validate_consecutive_load(
    db: Session,
    rule_type: str,
    scope: dict[str, Any],
    parameters: dict[str, Any],
) -> None:
    if rule_type != "consecutive" or "block_length" not in parameters:
        return
    requirement_ids = {str(item) for item in scope.get("requirement_ids", []) if item}
    if not requirement_ids:
        raise DomainError("rule.consecutive_scope", "连堂规则必须选择课程任务")
    required_lessons = int(parameters["block_length"]) * int(
        parameters["block_occurrences_per_week"]
    ) + int(parameters["single_occurrences_per_week"])
    requirements = list(
        db.scalars(select(CourseRequirement).where(CourseRequirement.id.in_(requirement_ids)))
    )
    mismatched = [item.id for item in requirements if item.weekly_lessons != required_lessons]
    if len(requirements) != len(requirement_ids) or mismatched:
        raise DomainError(
            "rule.consecutive_load_mismatch",
            f"连堂与单节合计必须等于课程周课时（当前合计{required_lessons}节）",
            field_errors={"parameters": ["请调整连堂次数、单节次数或课程周课时"]},
        )


@router.post("/rules", response_model=RuleView)
def create_rule(
    payload: RuleCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("rules.manage")),
    db: Session = Depends(get_db),
) -> RuleRecord:
    term = _require_scoped_object(db, Term, payload.term_id, context, title="学期")
    _validate_rule_access_and_dates(
        db,
        context,
        term,
        payload.scope,
        payload.parameters,
        payload.effective_from,
        payload.effective_to,
    )
    definition = RuleDefinition(
        id="new",
        rule_type=payload.rule_type,
        schema_version=payload.schema_version,
        scope=payload.scope,
        hardness=payload.hardness,
        weight_level=payload.weight_level,
        parameters=payload.parameters,
        enabled=payload.enabled,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
    )
    try:
        errors = RuleRegistry.default().validate(definition)
    except ValueError as exc:
        errors = [str(exc)]
    if errors:
        raise DomainError("rule.invalid", "规则配置无效", field_errors={"parameters": errors})
    _validate_consecutive_load(db, payload.rule_type, payload.scope, payload.parameters)
    rule = RuleRecord(
        school_id=context.school_id,
        **payload.model_dump(),
        created_by=context.user.id,
        updated_by=context.user.id,
    )
    db.add(rule)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="rule.create",
        entity_type="rule",
        entity_id=rule.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    return rule


@router.patch("/rules/{rule_id}", response_model=RuleView)
def patch_rule(
    rule_id: str,
    payload: EntityPatch,
    request: Request,
    context: AuthContext = Depends(require_permission("rules.manage")),
    db: Session = Depends(get_db),
) -> RuleRecord:
    rule = db.scalar(
        select(RuleRecord)
        .where(RuleRecord.id == rule_id, RuleRecord.school_id == context.school_id)
        .with_for_update()
    )
    if rule is None:
        raise DomainError("rule.not_found", "规则不存在", status=404)
    if rule.revision != payload.expected_revision:
        raise DomainError("entity.revision_conflict", "规则已被其他用户修改", status=409)
    allowed = {
        "scope",
        "hardness",
        "weight_level",
        "parameters",
        "effective_from",
        "effective_to",
        "enabled",
    }
    if set(payload.changes) - allowed:
        raise DomainError("rule.fields", "包含不可修改的规则字段")
    term = _require_scoped_object(db, Term, rule.term_id, context, title="学期")
    candidate = {
        "scope": payload.changes.get("scope", rule.scope),
        "hardness": payload.changes.get("hardness", rule.hardness),
        "weight_level": payload.changes.get("weight_level", rule.weight_level),
        "parameters": payload.changes.get("parameters", rule.parameters),
        "effective_from": payload.changes.get("effective_from", rule.effective_from),
        "effective_to": payload.changes.get("effective_to", rule.effective_to),
        "enabled": payload.changes.get("enabled", rule.enabled),
    }
    _validate_rule_access_and_dates(
        db,
        context,
        term,
        candidate["scope"],
        candidate["parameters"],
        candidate["effective_from"],
        candidate["effective_to"],
    )
    definition = RuleDefinition(
        id=rule.id,
        rule_type=rule.rule_type,
        schema_version=rule.schema_version,
        **candidate,
    )
    errors = RuleRegistry.default().validate(definition)
    if errors:
        raise DomainError("rule.invalid", "规则配置无效", field_errors={"parameters": errors})
    _validate_consecutive_load(db, rule.rule_type, candidate["scope"], candidate["parameters"])
    before = {key: getattr(rule, key) for key in payload.changes}
    for key, value in payload.changes.items():
        setattr(rule, key, value)
    rule.updated_by = context.user.id
    rule.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="rule.update",
        entity_type="rule",
        entity_id=rule.id,
        trace_id=trace_id(request),
        before=before,
        after=payload.changes,
    )
    db.commit()
    return rule


@router.post("/prechecks", response_model=ReadinessResponse)
def run_precheck(
    term_id: str,
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能运行排课检查", status=403)
    result = calculate_readiness(
        db,
        context.school_id,
        term_id,
        grade_scope=(
            set(context.user.grade_scope) if context.user.role == "grade_scheduler" else None
        ),
    )

    if not has_permission(context, "student.pii.view"):
        result = {**result, "issues": []}
    return result


@router.post("/imports", response_model=ImportSummary)
async def upload_import(
    term_id: str = Form(...),
    import_type: str = Form(...),
    mode: str = Form(default="upsert"),
    encoding: str | None = Form(default=None),
    file: UploadFile = File(...),
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_scoped_object(db, Term, term_id, context, title="学期")
    if not suffix_of(file.filename):
        raise DomainError(
            "import.file_type",
            "仅支持 Excel 或 CSV 文件",
            detail="可上传 .xlsx 或 .csv。",
        )
    content = await read_upload_limited(
        file,
        max_bytes=20 * 1024 * 1024,
        code="import.file_size",
        title="文件不能超过 20MB",
    )
    table = parse_tabular(content, file.filename, encoding=encoding)
    mapping = auto_mapping(import_type, table.headers)
    batch = ImportBatch(
        school_id=context.school_id,
        term_id=term_id,
        import_type=import_type,
        mode=mode,
        filename=file.filename or "upload",
        storage_path="pending",
        file_sha256=hashlib.sha256(content).hexdigest(),
        mapping=mapping,
        rows=table.rows,
        summary={"rows": len(table.rows), "source": _source_metadata(table)},
        created_by=context.user.id,
    )
    safe_filename = Path(batch.filename).name
    storage_path = f"imports/{context.school_id}/{batch.id}/{safe_filename}"
    get_file_storage().put(
        storage_path,
        content,
        "text/csv"
        if suffix_of(batch.filename) in CSV_SUFFIXES
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    batch.storage_path = storage_path
    db.add(batch)
    db.flush()
    _ensure_import_access(context, batch, db)
    issues = validate_batch(db, batch)
    db.commit()
    return import_summary(batch, issues)


def _source_metadata(table: Any) -> dict[str, Any]:
    return {
        "headers": list(table.headers),
        "encoding": table.encoding,
        "sheet_name": table.sheet_name,
        "overflow_rows": list(table.overflow_rows),
        "short_rows": list(table.short_rows),
        "unnamed_columns": list(table.unnamed_columns),
    }


def _issue_view(item: ImportIssue) -> dict[str, Any]:
    return {
        "level": item.level,
        "code": item.code,
        "title": f"第 {item.row_number} 行" if item.row_number > 1 else "文件级检查",
        "detail": item.message,
        "related_entities": [],
        "remediation": [],
        "row_number": item.row_number,
        "field": item.field,
    }


def import_summary(batch: ImportBatch, issues: list[ImportIssue]) -> dict[str, Any]:
    views = [_issue_view(item) for item in issues]
    source = (batch.summary or {}).get("source") or {}
    headers = [str(name) for name in source.get("headers") or []]
    try:
        schema = IMPORT_SCHEMA_REGISTRY.get(batch.import_type)
    except DomainError:
        schema = None
    field_results = []
    if schema is not None:
        reverse = {field: column for column, field in batch.mapping.items()}
        field_results = [
            {
                "field": spec.name,
                "label": spec.display_name,
                "kind": spec.kind,
                "required": spec.required,
                "source_column": reverse.get(spec.name),
            }
            for spec in schema.fields
        ]
    unmapped = [name for name in headers if name not in batch.mapping]
    return {
        "batch_id": batch.id,
        "status": batch.status,
        "filename": batch.filename,
        "import_type": batch.import_type,
        "mapping": batch.mapping,
        "summary": batch.summary,
        "issues": views,
        "headers": headers,
        "unmapped_columns": unmapped,
        "field_results": field_results,
        "pending": [view for view in views if view["level"] == "pending"],
        "preview_rows": mapped_rows(batch)[:20],
    }


def _ensure_import_access(
    context: AuthContext,
    batch: ImportBatch,
    db: Session,
) -> None:
    if context.user.role != "grade_scheduler":
        return
    if batch.created_by != context.user.id:
        raise DomainError(
            "auth.grade_forbidden",
            "不能访问其他用户的导入批次",
            status=403,
        )
    ensure_batch_grade_scope(db, batch, set(context.user.grade_scope))


@router.post("/imports/{batch_id}/mapping", response_model=ImportSummary)
def set_import_mapping(
    batch_id: str,
    payload: ImportMappingRequest,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    batch = db.scalar(
        select(ImportBatch)
        .where(ImportBatch.id == batch_id, ImportBatch.school_id == context.school_id)
        .with_for_update()
    )
    if batch is None:
        raise DomainError("import.not_found", "导入批次不存在", status=404)
    _ensure_import_access(context, batch, db)
    if batch.status == "committed":
        raise DomainError("import.already_committed", "已提交的导入批次不能再修改", status=409)
    schema = IMPORT_SCHEMA_REGISTRY.get(batch.import_type)
    source = (batch.summary or {}).get("source")
    if isinstance(source, dict):
        source_headers = {str(name) for name in source.get("headers", [])}
    else:
        source_headers = set(batch.rows[0]) - {"__row__"} if batch.rows else set()
    unknown_sources = sorted(set(payload.mapping) - source_headers)
    unknown_targets = sorted(set(payload.mapping.values()) - set(schema.field_names))
    duplicate_targets = sorted(
        target
        for target in set(payload.mapping.values())
        if list(payload.mapping.values()).count(target) > 1
    )
    if unknown_sources or unknown_targets or duplicate_targets:
        details = []
        if unknown_sources:
            details.append(f"不存在的来源列：{'、'.join(unknown_sources)}")
        if unknown_targets:
            details.append(f"未知系统字段：{'、'.join(unknown_targets)}")
        if duplicate_targets:
            details.append(f"重复映射的系统字段：{'、'.join(duplicate_targets)}")
        raise DomainError(
            "import.invalid_mapping",
            "字段映射无效",
            status=422,
            detail="；".join(details),
        )
    batch.mapping = payload.mapping
    batch.revision += 1
    issues = validate_batch(db, batch)
    db.commit()
    return import_summary(batch, issues)


@router.post("/imports/{batch_id}/validate", response_model=ImportSummary)
def validate_import(
    batch_id: str,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    batch = db.scalar(
        select(ImportBatch)
        .where(ImportBatch.id == batch_id, ImportBatch.school_id == context.school_id)
        .with_for_update()
    )
    if batch is None:
        raise DomainError("import.not_found", "导入批次不存在", status=404)
    _ensure_import_access(context, batch, db)
    if batch.status == "committed":
        raise DomainError("import.already_committed", "已提交的导入批次不能重新校验", status=409)
    issues = validate_batch(db, batch)
    db.commit()
    return import_summary(batch, issues)


@router.get("/imports/{batch_id}/issues", response_model=ImportSummary)
def get_import_issues(
    batch_id: str,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    batch = db.scalar(
        select(ImportBatch).where(
            ImportBatch.id == batch_id, ImportBatch.school_id == context.school_id
        )
    )
    if batch is None:
        raise DomainError("import.not_found", "导入批次不存在", status=404)
    _ensure_import_access(context, batch, db)
    issues = list(db.scalars(select(ImportIssue).where(ImportIssue.batch_id == batch_id)))
    return import_summary(batch, issues)


@router.post("/imports/{batch_id}/commit", response_model=ImportSummary)
def commit_import(
    batch_id: str,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    confirm_pending: bool = Header(default=False, alias="X-Confirm-Pending"),
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="import.commit",
        idempotency_key=idempotency_key,
        payload={"batch_id": batch_id},
        resource_type="import_batch",
    )
    if not is_new:
        existing_batch = (
            db.get(ImportBatch, idempotency.resource_id) if idempotency.resource_id else None
        )
        if existing_batch is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        return import_summary(existing_batch, [])
    batch = db.scalar(
        select(ImportBatch)
        .where(ImportBatch.id == batch_id, ImportBatch.school_id == context.school_id)
        .with_for_update()
    )
    if batch is None:
        raise DomainError("import.not_found", "导入批次不存在", status=404)
    _ensure_import_access(context, batch, db)
    if batch.status == "committed":
        complete_idempotent_operation(idempotency, batch.id)
        db.commit()
        return import_summary(batch, [])
    if int((batch.summary or {}).get("pending") or 0) > 0 and not confirm_pending:
        raise DomainError(
            "import.pending_confirmation_required",
            "仍有待补充事项，请明确确认后再导入",
            status=409,
        )
    commit_batch(db, batch, context.user.id)
    batch.committed_at = datetime.now(UTC)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="import.commit",
        entity_type="import_batch",
        entity_id=batch.id,
        trace_id=trace_id(request),
        after={"idempotency_key": idempotency_key, **batch.summary},
    )
    complete_idempotent_operation(idempotency, batch.id)
    db.commit()
    return import_summary(batch, [])
