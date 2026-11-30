from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    Request,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.api.route_access import (
    _ensure_plan_access,
    _ensure_schedule_job_access,
    _schedule_job_visible,
    _visible_version_entries,
    trace_id,
)
from backend.api.schemas import (
    ScheduleJobView,
    SchedulePlanCreate,
    SchedulePlanView,
)
from backend.api.security import (
    AuthContext,
    require_permission,
    stream_authorized,
)
from backend.infrastructure.database import SessionLocal, get_db, set_tenant
from backend.infrastructure.models import (
    AdminClass,
    JobEvent,
    ScheduleEntry,
    ScheduleJob,
    SchedulePlan,
    ScheduleVersion,
    TeachingClass,
    Term,
)
from backend.services.audit import audit, dispatch_local_outbox, enqueue_outbox
from backend.services.idempotency import (
    begin_idempotent_operation,
    complete_idempotent_operation,
)
from backend.services.scheduling import (
    add_job_event,
    create_snapshot,
)
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


@router.post("/schedule-plans", response_model=SchedulePlanView)
def create_schedule_plan(
    payload: SchedulePlanCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> SchedulePlan:
    operation = None
    if idempotency_key is not None:
        operation, is_new = begin_idempotent_operation(
            db,
            school_id=context.school_id,
            actor_id=context.user.id,
            operation="schedule.plan.create",
            idempotency_key=idempotency_key,
            payload=payload.model_dump(mode="json"),
            resource_type="schedule_plan",
        )
        if not is_new:
            existing = (
                db.get(SchedulePlan, operation.resource_id) if operation.resource_id else None
            )
            if existing is None:
                raise DomainError(
                    "idempotency.operation_in_progress", "相同请求正在处理中", status=409
                )
            _ensure_plan_access(context, existing)
            return existing
    term = db.scalar(
        select(Term).where(
            Term.id == payload.term_id,
            Term.school_id == context.school_id,
        )
    )
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    if payload.scope.get("type") not in {"grade", "all"}:
        raise DomainError(
            "schedule.scope_invalid",
            "排课范围仅支持全校或年级",
            status=409,
        )
    effective_from = payload.effective_from or term.starts_on
    effective_to = payload.effective_to or term.ends_on
    if (
        effective_from < term.starts_on
        or effective_to > term.ends_on
        or effective_to < effective_from
    ):
        raise DomainError(
            "schedule.effective_range_invalid",
            "排课生效范围必须位于学期日期内",
            status=409,
        )
    requested_grades = set(payload.scope.get("grades", []))
    known_grades = set(
        db.scalars(
            select(AdminClass.grade).where(
                AdminClass.school_id == context.school_id,
                AdminClass.term_id == payload.term_id,
            )
        )
    ) | set(
        db.scalars(
            select(TeachingClass.grade).where(
                TeachingClass.school_id == context.school_id,
                TeachingClass.term_id == payload.term_id,
            )
        )
    )
    if requested_grades and not requested_grades.issubset(known_grades):
        raise DomainError(
            "entity.reference_invalid",
            "排课范围包含当前学期不存在的年级",
            status=409,
        )
    if context.user.role == "grade_scheduler" and (
        not requested_grades or not requested_grades.issubset(set(context.user.grade_scope))
    ):
        raise DomainError(
            "auth.grade_forbidden",
            "排课范围超出允许年级",
            status=403,
        )
    if payload.base_version_id:
        base_version = db.scalar(
            select(ScheduleVersion).where(
                ScheduleVersion.id == payload.base_version_id,
                ScheduleVersion.school_id == context.school_id,
                ScheduleVersion.term_id == payload.term_id,
            )
        )
        if base_version is None:
            raise DomainError(
                "entity.reference_invalid",
                "基础课表不存在、跨学校或跨学期",
                status=409,
            )
        if payload.base_revision is not None and payload.base_revision != base_version.revision:
            raise DomainError(
                "schedule.revision_conflict", "基础课表已变化，请重新选择保留范围", status=409
            )
        if context.user.role == "grade_scheduler":
            all_entry_count = db.scalar(
                select(func.count(ScheduleEntry.id)).where(
                    ScheduleEntry.version_id == base_version.id,
                    ScheduleEntry.school_id == context.school_id,
                )
            )
            if len(_visible_version_entries(db, context, base_version.id)) != int(
                all_entry_count or 0
            ):
                raise DomainError(
                    "auth.grade_forbidden",
                    "基础课表包含权限范围外的年级",
                    status=403,
                )
    values = payload.model_dump(exclude={"effective_from", "effective_to"})
    plan = SchedulePlan(
        school_id=context.school_id,
        **values,
        effective_from=effective_from,
        effective_to=effective_to,
        created_by=context.user.id,
    )
    db.add(plan)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule_plan.create",
        entity_type="schedule_plan",
        entity_id=plan.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    if operation is not None:
        complete_idempotent_operation(operation, plan.id)
    db.commit()
    return plan


@router.post("/schedule-jobs", response_model=ScheduleJobView)
def create_schedule_job(
    plan_id: str,
    background_tasks: BackgroundTasks,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> ScheduleJob:
    idempotency, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="schedule.run",
        idempotency_key=idempotency_key,
        payload={"plan_id": plan_id},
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
        _ensure_schedule_job_access(db, context, existing_job)
        return existing_job
    plan = db.scalar(
        select(SchedulePlan).where(
            SchedulePlan.id == plan_id, SchedulePlan.school_id == context.school_id
        )
    )
    if plan is None:
        raise DomainError("schedule.plan_not_found", "排课方案不存在", status=404)
    _ensure_plan_access(context, plan)
    snapshot = create_snapshot(db, plan)
    job = ScheduleJob(
        school_id=context.school_id,
        plan_id=plan.id,
        snapshot_id=snapshot.id,
        created_by=context.user.id,
    )
    db.add(job)
    db.flush()
    add_job_event(db, job, "job.created", {"stage": job.stage, "progress": 0})
    message = enqueue_outbox(
        db,
        school_id=context.school_id,
        topic="schedule.run",
        aggregate_id=job.id,
        payload={"job_id": job.id, "idempotency_key": idempotency_key},
    )
    complete_idempotent_operation(idempotency, job.id)
    db.commit()
    if not get_settings().use_celery:
        background_tasks.add_task(dispatch_local_outbox, message.id, context.school_id)
    return job


@router.get("/schedule-jobs/{job_id}", response_model=ScheduleJobView)
def get_schedule_job(
    job_id: str,
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> ScheduleJob:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能查看排课任务", status=403)
    job = db.scalar(
        select(ScheduleJob).where(
            ScheduleJob.id == job_id, ScheduleJob.school_id == context.school_id
        )
    )
    if job is None:
        raise DomainError("schedule.job_not_found", "排课任务不存在", status=404)
    _ensure_schedule_job_access(db, context, job)
    return job


@router.post("/schedule-jobs/{job_id}/cancel", response_model=ScheduleJobView)
def cancel_schedule_job(
    job_id: str,
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> ScheduleJob:
    job = db.scalar(
        select(ScheduleJob).where(
            ScheduleJob.id == job_id, ScheduleJob.school_id == context.school_id
        )
    )
    if job is None:
        raise DomainError("schedule.job_not_found", "排课任务不存在", status=404)
    _ensure_schedule_job_access(db, context, job)
    if job.status in {"completed", "failed", "cancelled"}:
        return job
    job.cancel_requested = True
    job.revision += 1
    db.commit()
    return job


@router.get("/schedule-jobs", response_model=list[ScheduleJobView])
def list_schedule_jobs(
    term_id: str,
    active_only: bool = True,
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> list[ScheduleJob]:
    """Jobs for a term, so a reloaded page can resume an in-flight run."""
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能查看排课任务", status=403)
    statement = (
        select(ScheduleJob)
        .join(SchedulePlan, SchedulePlan.id == ScheduleJob.plan_id)
        .where(
            ScheduleJob.school_id == context.school_id,
            SchedulePlan.term_id == term_id,
        )
        .order_by(ScheduleJob.created_at.desc())
        .limit(20)
    )
    if active_only:
        statement = statement.where(ScheduleJob.status.not_in(("completed", "failed", "cancelled")))
    jobs = list(db.scalars(statement))
    if context.user.role == "grade_scheduler":
        return [job for job in jobs if _schedule_job_visible(db, context, job)]
    return jobs


@router.get("/schedule-jobs/{job_id}/events")
async def schedule_job_events(
    job_id: str,
    request: Request,
    last_sequence: int = 0,
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能查看排课任务", status=403)
    job = db.scalar(
        select(ScheduleJob).where(
            ScheduleJob.id == job_id, ScheduleJob.school_id == context.school_id
        )
    )
    if job is None:
        raise DomainError("schedule.job_not_found", "排课任务不存在", status=404)
    _ensure_schedule_job_access(db, context, job)

    # Resume where the previous connection stopped: EventSource replays
    # Last-Event-ID automatically, and an explicit cursor is accepted too.
    resume_from = last_sequence if last_sequence > 0 else 0
    header_value = request.headers.get("last-event-id")
    if header_value and header_value.isdigit():
        resume_from = max(resume_from, int(header_value))

    async def stream() -> AsyncIterator[str]:
        last_sequence = resume_from
        while True:
            with SessionLocal() as event_db:
                if event_db.bind is not None and event_db.bind.dialect.name == "postgresql":
                    set_tenant(event_db, context.school_id)
                if not stream_authorized(event_db, context, "schedule.run"):
                    return
                events = list(
                    event_db.scalars(
                        select(JobEvent)
                        .where(
                            JobEvent.job_id == job_id,
                            JobEvent.school_id == context.school_id,
                            JobEvent.sequence > last_sequence,
                        )
                        .order_by(JobEvent.sequence)
                    )
                )
                for event in events:
                    last_sequence = event.sequence
                    yield (
                        f"id: {event.sequence}\n"
                        f"event: {event.event_type}\n"
                        f"data: {json.dumps(event.payload, ensure_ascii=False)}\n\n"
                    )
                current = event_db.get(ScheduleJob, job_id)
                if current and current.status in {"completed", "failed", "cancelled"}:
                    break
            await asyncio.sleep(0.75)

    return StreamingResponse(stream(), media_type="text/event-stream")
