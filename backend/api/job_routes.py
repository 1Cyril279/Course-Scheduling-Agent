"""Manual recovery uses the original resource's authorization and HTTP idempotency."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.ai_routes import _conversion_view, _get_owned_job
from backend.api.ai_session_routes import _session_view
from backend.api.route_access import _ensure_export_access, _ensure_schedule_job_access
from backend.api.schemas import AIConversionView, AIIntakeSessionView, ExportView, ScheduleJobView
from backend.api.security import AuthContext, require_any_permission, require_permission
from backend.api.version_routes import get_export
from backend.infrastructure.database import get_db
from backend.infrastructure.models import ScheduleJob
from backend.services.ai_intake import ensure_profile_visible
from backend.services.audit import audit, dispatch_local_outbox
from backend.services.idempotency import begin_idempotent_operation, complete_idempotent_operation
from backend.services.job_execution import Job, retry_job
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


class JobRetryRequest(BaseModel):
    expected_revision: int = Field(ge=1)


def _retry(
    db: Session,
    job: Job,
    payload: JobRetryRequest,
    key: str,
    context: AuthContext,
    request: Request,
    background: BackgroundTasks,
) -> None:
    operation, is_new = begin_idempotent_operation(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        operation="job.retry",
        idempotency_key=key,
        payload={"kind": job.__tablename__, "id": job.id, **payload.model_dump()},
        resource_type=job.__tablename__,
    )
    if not is_new:
        return
    db.refresh(job, with_for_update=True)
    retry_job(db, job, payload.expected_revision)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="job.retry",
        entity_type=job.__tablename__,
        entity_id=job.id,
        trace_id=request.state.trace_id,
        after={"execution_round": job.execution_round},
    )
    complete_idempotent_operation(operation, job.id)
    db.flush()
    from sqlalchemy import select

    from backend.infrastructure.models import OutboxMessage

    message = db.scalar(
        select(OutboxMessage)
        .where(
            OutboxMessage.school_id == context.school_id,
            OutboxMessage.aggregate_id == job.id,
            OutboxMessage.status == "pending",
        )
        .order_by(OutboxMessage.created_at.desc())
    )
    db.commit()
    if message and not get_settings().use_celery:
        background.add_task(dispatch_local_outbox, message.id, context.school_id)


@router.post("/schedule-jobs/{job_id}/retry", response_model=ScheduleJobView)
def retry_schedule(
    job_id: str,
    payload: JobRetryRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("schedule.run")),
    db: Session = Depends(get_db),
) -> ScheduleJob:
    job = db.get(ScheduleJob, job_id)
    if job is None or job.school_id != context.school_id:
        raise DomainError("schedule.job_not_found", "排课任务不存在", status=404)
    _ensure_schedule_job_access(db, context, job)
    _retry(db, job, payload, key, context, request, background_tasks)
    return job


@router.post("/ai/jobs/{job_id}/retry", response_model=AIConversionView | AIIntakeSessionView)
def retry_ai(
    job_id: str,
    payload: JobRetryRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_permission("ai.convert")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = _get_owned_job(db, job_id, context)
    profile = ensure_profile_visible(
        db, job.provider_profile_id, context.school_id, context.user.id
    )
    if not profile.enabled:
        raise DomainError("ai.provider_unavailable", "AI 接入配置不可用", status=409)
    _retry(db, job, payload, key, context, request, background_tasks)
    return _session_view(db, job) if job.mode == "intake_session" else _conversion_view(db, job)


@router.post("/exports/{export_id}/retry", response_model=ExportView)
def retry_export(
    export_id: str,
    payload: JobRetryRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    key: str = Header(alias="Idempotency-Key"),
    context: AuthContext = Depends(require_any_permission("report.export", "report.export.own")),
    db: Session = Depends(get_db),
) -> Job:
    job = get_export(export_id, context, db)
    _ensure_export_access(db, context, job)
    _retry(db, job, payload, key, context, request, background_tasks)
    return job
