from __future__ import annotations

import hashlib
from io import BytesIO
from typing import Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    Request,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.route_access import (
    _ensure_entry_access,
    _ensure_export_access,
    _require_version_access,
    _version_fully_visible,
    _visible_version_entries,
    trace_id,
)
from backend.api.schemas import (
    EntryView,
    ExportRequest,
    ExportView,
    LocalReplanRequest,
    MovePreviewRequest,
    MovePreviewResponse,
    PublishRequest,
    ScheduleCommandRequest,
    ScheduleConfigView,
    ScheduleJobView,
    ScheduleValidationResponse,
    ScheduleVersionDiffView,
    ScheduleVersionView,
    StrategyDecisionRequest,
)
from backend.api.security import (
    AuthContext,
    ensure_permission,
    get_auth_context,
    has_permission,
    require_any_permission,
    require_permission,
)
from backend.infrastructure.database import get_db
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    ExportJob,
    JobEvent,
    Room,
    ScheduleCommand,
    ScheduleConfig,
    ScheduleEntry,
    ScheduleJob,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
    WalkingGroup,
)
from backend.services.audit import audit, dispatch_local_outbox, enqueue_outbox
from backend.services.idempotency import (
    begin_idempotent_operation,
    complete_idempotent_operation,
)
from backend.services.reporting import export_download
from backend.services.schedule_config import (
    published_config,
)
from backend.services.schedule_diff import compare_assignments, snapshot_roster
from backend.services.scheduling import (
    add_job_event,
    create_snapshot,
    expand_local_scope,
    local_scope_entries,
)
from backend.services.timetable import (
    apply_command,
    preview_move,
    publish_version,
    validate_version,
    version_entries,
)
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


@router.get("/schedule-versions", response_model=list[ScheduleVersionView])
def list_schedule_versions(
    term_id: str,
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    ensure_permission(context, "schedule.view.all", "schedule.view.own", "schedule.view.published")
    versions = list(
        db.scalars(
            select(ScheduleVersion)
            .where(
                ScheduleVersion.school_id == context.school_id,
                ScheduleVersion.term_id == term_id,
            )
            .order_by(ScheduleVersion.updated_at.desc())
        )
    )
    if context.user.role == "teacher":
        versions = [item for item in versions if item.state == "published"]
    if context.user.role == "teacher" and not has_permission(context, "schedule.view.published"):
        if not context.user.teacher_id:
            versions = []
        else:
            visible_version_ids = set(
                db.scalars(
                    select(ScheduleEntry.version_id).where(
                        ScheduleEntry.school_id == context.school_id,
                        ScheduleEntry.teacher_id == context.user.teacher_id,
                    )
                )
            )
            versions = [item for item in versions if item.id in visible_version_ids]
    elif context.user.role == "grade_scheduler":
        versions = [item for item in versions if _visible_version_entries(db, context, item.id)]
    result: list[dict[str, Any]] = []
    for version in versions:
        protected = (
            not has_permission(context, "student.pii.view") or context.user.role == "teacher"
        ) or (
            context.user.role == "grade_scheduler"
            and not _version_fully_visible(db, context, version.id)
        )
        result.append(
            {
                **ScheduleVersionView.model_validate(version).model_dump(exclude={"entries"}),
                **(
                    {"validation_report": {}, "incomplete_reasons": [], "strategy_review": {}}
                    if protected
                    else {}
                ),
                "entries": [],
            }
        )
    return result


def _version_entry_view(
    db: Session,
    context: AuthContext,
    entry: ScheduleEntry,
) -> dict[str, Any]:
    """Serialize one already-visible entry with only its related display names."""
    result = EntryView.model_validate(entry).model_dump(mode="json")
    if not has_permission(context, "student.pii.view"):
        result["notes"] = {}
    result["manual_fields"] = (entry.notes or {}).get("manual_fields", [])
    teacher = db.get(Teacher, entry.teacher_id)
    room = db.get(Room, entry.room_id) if entry.room_id else None
    target_model = AdminClass if entry.target_type == "admin_class" else TeachingClass
    target = db.get(target_model, entry.target_id)
    requirement = db.get(CourseRequirement, entry.requirement_id)
    subject = db.get(Subject, requirement.subject_id) if requirement is not None else None
    walking_group = db.get(WalkingGroup, entry.walking_group_id) if entry.walking_group_id else None
    # The entry has already passed _visible_version_entries.  Names below are
    # scoped to that same entry and never turn into an entity-list response.
    result.update(
        {
            "teacher_name": teacher.name if teacher is not None else None,
            "room_name": room.name if room is not None else None,
            "target_name": getattr(target, "name", None) if target is not None else None,
            "subject_name": subject.name if subject is not None else None,
            "walking_group_name": walking_group.name if walking_group is not None else None,
        }
    )
    return result


def _version_activities(
    db: Session,
    version: ScheduleVersion,
    context: AuthContext | None = None,
) -> list[dict[str, Any]]:
    if not version.snapshot_id:
        return []
    snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
    if snapshot is None:
        return []
    payload = snapshot.payload or {}
    slots = {
        str(item.get("key")): str(item.get("id"))
        for item in payload.get("slots", [])
        if item.get("key") is not None and item.get("id") is not None
    }
    result: list[dict[str, Any]] = []
    visible_entries: list[ScheduleEntry] | None = None
    visible_target_ids: set[str] = set()
    visible_requirement_ids: set[str] = set()
    visible_teacher_ids: set[str] = set()
    visible_grades: set[str] = set()
    visible_slots: set[tuple[int, str]] = set()
    if context is not None and (
        context.user.role == "grade_scheduler"
        or (
            context.user.role == "teacher"
            and not has_permission(context, "schedule.view.published")
        )
    ):
        visible_entries = _visible_version_entries(db, context, version.id)
        visible_target_ids = {entry.target_id for entry in visible_entries}
        visible_requirement_ids = {entry.requirement_id for entry in visible_entries}
        visible_teacher_ids = {entry.teacher_id for entry in visible_entries}
        visible_slots = {(entry.day, entry.period_id) for entry in visible_entries}
        for entry in visible_entries:
            target_model = AdminClass if entry.target_type == "admin_class" else TeachingClass
            target = db.get(target_model, entry.target_id)
            target_grade = getattr(target, "grade", None) if target is not None else None
            if target_grade:
                visible_grades.add(str(target_grade))

    def activity_is_visible(scope: dict[str, Any], day: int, period_id: str) -> bool:
        if visible_entries is None:
            return True
        scope_type = str(scope.get("type") or "")
        target_ids = {str(item) for item in scope.get("target_ids", []) if item}
        requirement_ids = {str(item) for item in scope.get("requirement_ids", []) if item}
        teacher_ids = {str(item) for item in scope.get("teacher_ids", []) if item}
        scoped_grade = scope.get("grade") or (scope.get("value") if scope_type == "grade" else None)
        scoped_grades = {str(item) for item in scope.get("grades", []) if item}
        if scoped_grade:
            scoped_grades.add(str(scoped_grade))
        if scope_type in {"class", "target"}:
            return bool(target_ids.intersection(visible_target_ids))
        if scope_type == "grade":
            return bool(scoped_grades.intersection(visible_grades))
        if scope_type == "teacher":
            return bool(teacher_ids.intersection(visible_teacher_ids))
        if scope_type in {"requirement", "course"}:
            return bool(requirement_ids.intersection(visible_requirement_ids))
        if scope_type in {"all", "school", ""}:
            # A restricted user sees a school-wide activity only when it
            # occupies a slot in the part of the version they can see.
            return (day, period_id) in visible_slots
        return False

    for activity in payload.get("activities", []):
        if activity.get("display_mode") != "visible":
            continue
        scope = activity.get("scope") or {}
        for slot in activity.get("slots", []):
            key = str(slot)
            try:
                day = int(key.split(":", 1)[0])
            except (ValueError, IndexError):
                continue
            period_id = slots.get(key)
            if not period_id:
                continue
            if not activity_is_visible(scope, day, period_id):
                continue
            activity_target_ids = [str(item) for item in scope.get("target_ids", []) if item]
            if visible_entries is not None:
                activity_target_ids = [
                    target_id
                    for target_id in activity_target_ids
                    if target_id in visible_target_ids
                ]
            result.append(
                {
                    "id": f"{activity['id']}:{key}",
                    "name": str(activity.get("name") or "固定活动"),
                    "day": day,
                    "period_id": period_id,
                    "target_ids": activity_target_ids,
                    "grade": (
                        str(scope.get("grade"))
                        if scope.get("type") == "grade" and scope.get("grade")
                        else None
                    ),
                    "display_mode": "visible",
                }
            )
    return result


def _version_display_metadata(db: Session, context: AuthContext, version_id: str) -> dict[str, Any]:
    entries = _visible_version_entries(db, context, version_id)
    admin_ids = {e.target_id for e in entries if e.target_type == "admin_class"}
    teaching_ids = {e.target_id for e in entries if e.target_type == "teaching_class"}
    admin_teaching: dict[str, list[str]] = {}
    # Project walking lessons through actual members, never through names. Only
    # include classes and teaching targets already visible in this version.
    if admin_ids and teaching_ids:
        pairs = db.execute(
            select(Student.admin_class_id, TeachingClassMembership.teaching_class_id)
            .join(TeachingClassMembership, TeachingClassMembership.student_id == Student.id)
            .where(
                Student.school_id == context.school_id,
                TeachingClassMembership.school_id == context.school_id,
                Student.admin_class_id.in_(admin_ids),
                TeachingClassMembership.teaching_class_id.in_(teaching_ids),
            )
            .distinct()
            .order_by(Student.admin_class_id, TeachingClassMembership.teaching_class_id)
        )
        for admin_id, teaching_id in pairs:
            admin_teaching.setdefault(admin_id, []).append(teaching_id)

    def records(model: Any, identifiers: set[str], fields: list[str]) -> list[dict[str, Any]]:
        if not identifiers:
            return []
        return [
            {"id": item.id, **{field: getattr(item, field) for field in fields}}
            for item in db.scalars(
                select(model).where(model.school_id == context.school_id, model.id.in_(identifiers))
            )
        ]

    return {
        "admin_class_teaching_classes": admin_teaching,
        "teachers": records(
            Teacher, {e.teacher_id for e in entries}, ["name", "subject_code", "grade_ids"]
        ),
        "rooms": records(Room, {e.room_id for e in entries if e.room_id}, ["name"]),
        "admin_classes": records(
            AdminClass,
            {e.target_id for e in entries if e.target_type == "admin_class"},
            ["name", "grade"],
        ),
        "teaching_classes": records(
            TeachingClass,
            {e.target_id for e in entries if e.target_type == "teaching_class"},
            ["name", "grade"],
        ),
    }


@router.get("/schedule-versions/{version_id}", response_model=ScheduleVersionView)
def get_schedule_version(
    version_id: str,
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    version = _require_version_access(db, context, version_id)
    protected = (
        not has_permission(context, "student.pii.view") or context.user.role == "teacher"
    ) or (
        context.user.role == "grade_scheduler"
        and not _version_fully_visible(db, context, version_id)
    )
    quality = (version.validation_report or {}).get("quality") if not protected else None
    if quality is not None:
        completed = db.scalar(
            select(JobEvent)
            .join(ScheduleJob, ScheduleJob.id == JobEvent.job_id)
            .where(
                ScheduleJob.result_version_id == version.id,
                JobEvent.school_id == context.school_id,
                JobEvent.event_type == "job.completed",
            )
            .order_by(JobEvent.created_at.desc())
            .limit(1)
        )
        if completed is not None:
            event = completed.payload
            metrics = event.get("solver_metrics", {})
            quality = {
                **quality,
                "solver_status": event.get("solver_status"),
                "generated_revision": event.get("generated_revision"),
                "layers": metrics.get("layers", []) if not (
                    metrics.get("warm_start_fallback")
                    or metrics.get("objective_cleared_for_feasibility")
                ) else [],
            }
    return {
        **ScheduleVersionView.model_validate(version).model_dump(exclude={"entries", "activities"}),
        **(
            {"validation_report": {}, "incomplete_reasons": [], "strategy_review": {}}
            if protected
            else {}
        ),
        "entries": [
            _version_entry_view(db, context, entry)
            for entry in _visible_version_entries(db, context, version_id)
        ],
        "quality": quality,
        "activities": _version_activities(db, version, context),
        "display_metadata": _version_display_metadata(db, context, version_id),
    }


@router.get(
    "/schedule-versions/{version_id}/schedule-config",
    response_model=ScheduleConfigView,
)
def get_version_schedule_config(
    version_id: str,
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ScheduleConfig:
    version = _require_version_access(db, context, version_id)
    snapshot = db.get(ScheduleSnapshot, version.snapshot_id) if version.snapshot_id else None
    config_id = (
        str(snapshot.payload.get("term", {}).get("schedule_config_id", ""))
        if snapshot is not None
        else ""
    )
    config = db.scalar(
        select(ScheduleConfig).where(
            ScheduleConfig.id == config_id,
            ScheduleConfig.school_id == context.school_id,
        )
    )
    if config is None:
        config = published_config(db, context.school_id, version.term_id)
    if config is None:
        raise DomainError("schedule_config.not_found", "课表关联的作息不存在", status=404)
    return config


@router.post(
    "/schedule-versions/{version_id}/move-preview",
    response_model=MovePreviewResponse,
)
def preview_schedule_move(
    version_id: str,
    payload: MovePreviewRequest,
    context: AuthContext = Depends(require_permission("schedule.edit")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _ensure_entry_access(db, context, payload.entry_id, version_id=version_id)
    _ensure_entry_access(db, context, payload.swap_entry_id, version_id=version_id)
    return preview_move(
        db,
        context.school_id,
        version_id,
        payload.entry_id,
        payload.day,
        payload.period_id,
        payload.swap_entry_id,
        payload.expected_revision,
    )


@router.post("/schedule-versions/{version_id}/commands")
def apply_schedule_command(
    version_id: str,
    payload: ScheduleCommandRequest,
    request: Request,
    context: AuthContext = Depends(require_permission("schedule.edit")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="schedule.command",
        idempotency_key=payload.idempotency_key,
        payload={
            "version_id": version_id,
            "command_type": payload.command_type,
            "expected_revision": payload.expected_revision,
            "payload": payload.payload,
            "allow_conflicting_draft": payload.allow_conflicting_draft,
        },
        resource_type="schedule_command",
    )
    if not is_new:
        existing_command = (
            db.get(ScheduleCommand, idempotency.resource_id) if idempotency.resource_id else None
        )
        if existing_command is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        existing_version = db.get(ScheduleVersion, existing_command.version_id)
        if existing_version is None:
            raise DomainError(
                "schedule.version_not_found",
                "课表版本不存在",
                status=404,
            )
        return {
            "version_id": existing_version.id,
            "revision": existing_version.revision,
            "command_id": existing_command.id,
            "entries": [
                EntryView.model_validate(entry).model_dump(mode="json")
                for entry in _visible_version_entries(db, context, existing_version.id)
            ],
        }
    _ensure_entry_access(
        db,
        context,
        payload.payload.get("entry_id"),
        version_id=version_id,
    )
    _ensure_entry_access(
        db,
        context,
        payload.payload.get("swap_entry_id"),
        version_id=version_id,
    )
    if payload.command_type == "Undo":
        original = db.scalar(
            select(ScheduleCommand).where(
                ScheduleCommand.id == payload.payload.get("command_id"),
                ScheduleCommand.version_id == version_id,
                ScheduleCommand.school_id == context.school_id,
            )
        )
        if original:
            restored_ids = {
                state["entry_id"] for state in original.inverse_payload.get("entries", [])
            }
            if original.inverse_payload.get("entry_id"):
                restored_ids.add(original.inverse_payload["entry_id"])
            for entry_id in restored_ids:
                _ensure_entry_access(db, context, entry_id, version_id=version_id)
    version, command = apply_command(
        db,
        school_id=context.school_id,
        version_id=version_id,
        actor_id=context.user.id,
        command_type=payload.command_type,
        expected_revision=payload.expected_revision,
        payload=payload.payload,
        allow_conflicting_draft=payload.allow_conflicting_draft,
        idempotency_key=hashlib.sha256(
            f"{context.user.id}:{payload.idempotency_key}".encode()
        ).hexdigest(),
    )
    complete_idempotent_operation(idempotency, command.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action=f"schedule.{payload.command_type}",
        entity_type="schedule_version",
        entity_id=version_id,
        trace_id=trace_id(request),
        before=command.inverse_payload,
        after=payload.payload,
    )
    db.commit()
    return {
        "version_id": version.id,
        "revision": version.revision,
        "command_id": command.id,
        "entries": [
            EntryView.model_validate(entry).model_dump(mode="json")
            for entry in _visible_version_entries(db, context, version_id)
        ],
    }


def _entries_in_local_scope(
    entries: list[ScheduleEntry], scope: str, object_id: str
) -> list[ScheduleEntry]:
    """Compatibility wrapper for the shared preview/worker scope matcher."""
    return local_scope_entries(entries, scope, object_id)


def _expand_local_scope(
    entries: list[ScheduleEntry], seeds: list[ScheduleEntry]
) -> tuple[list[ScheduleEntry], list[str]]:
    """Compatibility wrapper for the shared preview/worker scope expansion."""
    return expand_local_scope(entries, seeds)


def _require_local_scope_seed(context: AuthContext, seeds: list[ScheduleEntry]) -> None:
    if seeds:
        return
    if context.user.role == "grade_scheduler":
        raise DomainError(
            "auth.grade_forbidden",
            "局部重排范围超出允许年级",
            status=403,
        )
    raise DomainError(
        "schedule.local_scope_empty",
        "所选局部重排范围没有可调整课程",
        status=409,
    )


def _require_local_replan_version_scope(
    db: Session,
    context: AuthContext,
    version_id: str,
) -> None:
    """Prevent a restricted replan from creating a partial replacement version.

    ``create_snapshot`` scopes requirements to a grade scheduler's allowed
    grades.  A mixed-grade base version would therefore produce a result that
    silently drops the entries outside that scope.  The regular plan API
    already rejects the same base-version combination; local replan must keep
    that invariant too.
    """
    if context.user.role == "grade_scheduler" and not _version_fully_visible(
        db, context, version_id
    ):
        raise DomainError(
            "auth.grade_forbidden",
            "混合年级课表不能在受限范围内执行局部重排",
            status=403,
        )


@router.post("/schedule-versions/{version_id}/local-replan-preview")
def local_replan_preview(
    version_id: str,
    payload: LocalReplanRequest,
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    version = db.scalar(
        select(ScheduleVersion).where(
            ScheduleVersion.id == version_id,
            ScheduleVersion.school_id == context.school_id,
        )
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    if version.revision != payload.expected_revision:
        raise DomainError("schedule.revision_conflict", "课表版本已变化", status=409)
    _require_local_replan_version_scope(db, context, version_id)
    entries = _visible_version_entries(db, context, version_id)
    seeds = _entries_in_local_scope(entries, payload.scope, payload.object_id)
    _require_local_scope_seed(context, seeds)
    affected, reasons = _expand_local_scope(entries, seeds)
    teachers = {entry.teacher_id for entry in affected}
    classes = {entry.target_id for entry in affected}
    rooms = {entry.room_id for entry in affected if entry.room_id}
    locked = sum(1 for entry in affected if entry.locked)
    return {
        "scope": payload.scope,
        "object_id": payload.object_id,
        "revision": version.revision,
        "impact": {
            "courses": len(affected),
            "requested_courses": len(seeds),
            "teachers": len(teachers),
            "classes": len(classes),
            "rooms": len(rooms),
            "locked_courses": locked,
            "unchanged_courses": len(entries) - len(affected),
        },
        "expansion": {
            "expanded": len(affected) > len(seeds),
            "additional_courses": len(affected) - len(seeds),
            "reasons": reasons,
        },
        # These are not measured by a preview; the solve result reports them.
        "predicted": {
            "computed": False,
            "reason": "得分变化需要实际求解，预览只给出影响范围。",
            "resolved_hard_conflicts": None,
            "new_soft_warnings": None,
            "score_delta": None,
        },
    }


@router.post(
    "/schedule-versions/{version_id}/local-replan",
    response_model=ScheduleJobView,
)
def local_replan(
    version_id: str,
    payload: LocalReplanRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> ScheduleJob:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="schedule.local_replan",
        idempotency_key=idempotency_key,
        payload={"version_id": version_id, **payload.model_dump(mode="json")},
        resource_type="schedule_job",
    )
    if not is_new:
        existing_job = (
            db.get(ScheduleJob, idempotency.resource_id) if idempotency.resource_id else None
        )
        if existing_job is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        return existing_job
    version = db.scalar(
        select(ScheduleVersion).where(
            ScheduleVersion.id == version_id,
            ScheduleVersion.school_id == context.school_id,
        )
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    if version.revision != payload.expected_revision:
        raise DomainError("schedule.revision_conflict", "课表版本已变化", status=409)
    _require_local_replan_version_scope(db, context, version_id)
    visible = _visible_version_entries(db, context, version_id)
    seeds = _entries_in_local_scope(visible, payload.scope, payload.object_id)
    _require_local_scope_seed(context, seeds)
    plan = SchedulePlan(
        school_id=context.school_id,
        term_id=version.term_id,
        name=f"{version.name} · 局部重排",
        scope={
            "type": "local",
            "scope": payload.scope,
            "object_id": payload.object_id,
            "grades": (
                sorted(context.user.grade_scope) if context.user.role == "grade_scheduler" else []
            ),
        },
        profile="preserve_base",
        base_version_id=version.id,
        base_revision=version.revision,
        preservation_mode=payload.preservation_mode,
        preserve_locked=True,
        effective_from=version.effective_from,
        effective_to=version.effective_to,
        created_by=context.user.id,
    )
    db.add(plan)
    db.flush()
    snapshot = create_snapshot(db, plan)
    job = ScheduleJob(
        school_id=context.school_id,
        plan_id=plan.id,
        snapshot_id=snapshot.id,
        created_by=context.user.id,
    )
    db.add(job)
    db.flush()
    add_job_event(db, job, "job.created", {"stage": "局部重排任务已创建"})
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="schedule.run",
        aggregate_id=job.id,
        payload={"job_id": job.id, "idempotency_key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, job.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule.local_replan",
        entity_type="schedule_version",
        entity_id=version_id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, context.school_id)
    return job


@router.get("/schedule-versions/{version_id}/conflicts")
def schedule_conflicts(
    version_id: str,
    context: AuthContext = Depends(require_permission("schedule.edit")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_version_access(db, context, version_id)
    if context.user.role == "grade_scheduler" and not _version_fully_visible(
        db, context, version_id
    ):
        raise DomainError(
            "auth.grade_forbidden",
            "混合年级版本不能在受限范围内执行完整校验",
            status=403,
        )
    return validate_version(db, context.school_id, version_id)


@router.post("/schedule-versions/{version_id}/strategy-decisions")
def record_strategy_decision(
    version_id: str,
    payload: StrategyDecisionRequest,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.edit")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from backend.services.soft_strategy import decide_strategy

    version = _require_version_access(db, context, version_id)
    if context.user.role == "grade_scheduler" and not _version_fully_visible(
        db, context, version_id
    ):
        raise DomainError("auth.grade_forbidden", "不能确认权限范围外的软限制", status=403)
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation=f"schedule.strategy_decision:{version_id}",
        idempotency_key=idempotency_key,
        payload=payload.model_dump(),
        resource_type="schedule_version",
    )
    if not is_new:
        return {
            "version_id": version.id,
            "revision": version.revision,
            "strategy_review": version.strategy_review,
        }
    validate_version(db, context.school_id, version_id)
    review = decide_strategy(
        version,
        expected_revision=payload.expected_revision,
        validation_digest=payload.validation_digest,
        decision=payload.decision,
        actor_id=context.user.id,
    )
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule.strategy_decision",
        entity_type="schedule_version",
        entity_id=version_id,
        trace_id=trace_id(request),
        after=review,
    )
    complete_idempotent_operation(operation, version.id)
    db.commit()
    return {"version_id": version.id, "revision": version.revision, "strategy_review": review}


@router.get("/schedule-versions/{version_id}/diff", response_model=ScheduleVersionDiffView)
def schedule_version_diff(
    version_id: str,
    other_version_id: str,
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    before = _require_version_access(db, context, version_id)
    after = _require_version_access(db, context, other_version_id)
    diff = compare_assignments(
        _visible_version_entries(db, context, version_id),
        _visible_version_entries(db, context, other_version_id),
    )
    affected_students = None
    roster_status = "not_visible"
    if (
        context.user.role != "teacher"
        and has_permission(context, "student.pii.view")
        and _version_fully_visible(db, context, version_id)
        and _version_fully_visible(db, context, other_version_id)
    ):
        students: set[str] = set()
        roster_status = "counted"
        for side, version in (("before", before), ("after", after)):
            affected = {
                change["requirement_id"] for change in diff["actual_changes"] if change[side]
            }
            if not affected:
                continue
            snapshot = (
                db.get(ScheduleSnapshot, version.snapshot_id) if version.snapshot_id else None
            )
            roster = snapshot_roster(snapshot, affected)
            if roster is None:
                roster_status = "roster_incomplete"
                break
            students.update(roster)
        if roster_status == "counted":
            affected_students = len(students)
    return {
        **diff,
        "affected_students": affected_students,
        "affected_students_status": roster_status,
    }


@router.post(
    "/schedule-versions/{version_id}/validate",
    response_model=ScheduleValidationResponse,
)
def validate_schedule_version(
    version_id: str,
    context: AuthContext = Depends(require_permission("schedule.edit")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    version = _require_version_access(db, context, version_id)
    if context.user.role == "grade_scheduler" and not _version_fully_visible(
        db, context, version_id
    ):
        raise DomainError(
            "auth.grade_forbidden",
            "混合年级版本不能在受限范围内执行完整校验",
            status=403,
        )
    result = validate_version(db, context.school_id, version_id)
    if version.state in {"editing", "draft", "incomplete_draft"}:
        db.commit()
    else:
        db.rollback()
    return result


@router.post("/schedule-versions/{version_id}/publish", response_model=ScheduleVersionView)
def publish_schedule_version(
    version_id: str,
    payload: PublishRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.publish")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="schedule.publish",
        idempotency_key=idempotency_key,
        payload={"version_id": version_id, **payload.model_dump(mode="json")},
        resource_type="schedule_version",
    )
    if not is_new:
        existing_version = (
            db.get(ScheduleVersion, idempotency.resource_id) if idempotency.resource_id else None
        )
        if existing_version is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        return {
            **ScheduleVersionView.model_validate(existing_version).model_dump(exclude={"entries"}),
            "entries": version_entries(db, context.school_id, existing_version.id),
        }
    version = publish_version(
        db,
        school_id=context.school_id,
        version_id=version_id,
        actor_id=context.user.id,
        name=payload.name,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        expected_revision=payload.expected_revision,
    )
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="schedule.published",
        aggregate_id=version.id,
        payload={"version_id": version.id, "idempotency_key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, version.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule.publish",
        entity_type="schedule_version",
        entity_id=version.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, context.school_id)
    return {
        **ScheduleVersionView.model_validate(version).model_dump(exclude={"entries"}),
        "entries": version_entries(db, context.school_id, version.id),
    }


@router.post("/exports", response_model=ExportView)
def create_export(
    payload: ExportRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_any_permission("report.export", "report.export.own")),
    db: Session = Depends(get_db),
) -> ExportJob:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="report.export",
        idempotency_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        resource_type="export_job",
    )
    if not is_new:
        existing_export = (
            db.get(ExportJob, idempotency.resource_id) if idempotency.resource_id else None
        )
        if existing_export is None:
            raise DomainError(
                "idempotency.operation_in_progress",
                "相同请求正在处理中",
                status=409,
            )
        _ensure_export_access(db, context, existing_export)
        return existing_export
    version = _require_version_access(db, context, payload.version_id)
    scope = dict(payload.scope)
    if not has_permission(context, "report.export"):
        if context.user.role != "teacher" or not context.user.teacher_id:
            raise DomainError("export.teacher_unbound", "请先绑定教师档案", status=409)
        if version.state != "published":
            raise DomainError("auth.forbidden", "只能导出已发布课表", status=403)
        if scope.get("type") != "teacher" or scope.get("teacher_ids") != [context.user.teacher_id]:
            raise DomainError("export.scope_forbidden", "只能下载本人课程", status=403)
        if not any(
            entry.teacher_id == context.user.teacher_id
            for entry in version_entries(db, context.school_id, version.id)
        ):
            raise DomainError("export.empty", "此版本没有本人课程", status=409)
        scope = {"type": "teacher", "teacher_ids": [context.user.teacher_id], "own_only": True}
    if scope.get("type", "all") not in {"all", "grade", "teacher", "class"}:
        raise DomainError("export.scope_invalid", "不支持的导出范围", status=409)
    if context.user.role == "grade_scheduler":
        scope = {"type": "grade", "grades": sorted(context.user.grade_scope)}
    export = ExportJob(
        school_id=context.school_id,
        version_id=payload.version_id,
        format=payload.format,
        scope=scope,
        created_by=context.user.id,
    )
    db.add(export)
    db.flush()
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="report.export",
        aggregate_id=export.id,
        payload={"export_id": export.id, "idempotency_key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, export.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="report.export",
        entity_type="export",
        entity_id=export.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, context.school_id)
    return export


@router.get("/exports/{export_id}", response_model=ExportView)
def get_export(
    export_id: str,
    context: AuthContext = Depends(require_any_permission("report.export", "report.export.own")),
    db: Session = Depends(get_db),
) -> ExportJob:
    export = db.scalar(
        select(ExportJob).where(ExportJob.id == export_id, ExportJob.school_id == context.school_id)
    )
    if export is None:
        raise DomainError("export.not_found", "导出任务不存在", status=404)
    _ensure_export_access(db, context, export)
    return export


@router.get("/exports/{export_id}/download")
def download_export(
    export_id: str,
    context: AuthContext = Depends(require_any_permission("report.export", "report.export.own")),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    export = db.scalar(
        select(ExportJob).where(ExportJob.id == export_id, ExportJob.school_id == context.school_id)
    )
    if export is None:
        raise DomainError("export.not_found", "导出任务不存在", status=404)
    _ensure_export_access(db, context, export)
    try:
        content, filename, content_type = export_download(export)
    except ValueError as exc:
        raise DomainError("export.not_ready", "导出文件尚未生成", status=409) from exc
    return StreamingResponse(
        BytesIO(content),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
