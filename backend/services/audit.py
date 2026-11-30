from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import AuditLog, OutboxMessage


def audit(
    db: Session,
    *,
    school_id: str,
    actor_id: str | None,
    action: str,
    entity_type: str,
    entity_id: str | None,
    trace_id: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            school_id=school_id,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            trace_id=trace_id,
            before=before,
            after=after,
        )
    )


def enqueue_outbox(
    db: Session,
    *,
    school_id: str,
    topic: str,
    aggregate_id: str,
    payload: dict[str, Any],
) -> OutboxMessage:
    # A delivery deadline also recovers messages lost after broker publication.
    from backend.infrastructure.models import AIConversionJob, ExportJob, ScheduleJob
    from backend.shared.config import get_settings

    models = {
        "schedule.run": ScheduleJob,
        "report.export": ExportJob,
        "ai.convert": AIConversionJob,
        "ai.intake": AIConversionJob,
    }
    model = models.get(topic)
    if model is not None:
        job = cast(ScheduleJob | AIConversionJob | ExportJob | None, db.get(model, aggregate_id))
        if job is not None:
            payload = {**payload, "round": job.execution_round}
        if job is not None and job.worker_claim is None:
            job.lease_expires_at = datetime.now(UTC) + timedelta(
                seconds=get_settings().job_lease_seconds
            )
    message = OutboxMessage(
        school_id=school_id,
        topic=topic,
        aggregate_id=aggregate_id,
        payload=payload,
    )
    db.add(message)
    return message


def dispatch_local_outbox(message_id: str, school_id: str) -> None:
    from backend.shared.config import get_settings

    if get_settings().app_env == "test":
        execute_local_outbox(message_id, school_id)


def execute_local_outbox(message_id: str, school_id: str) -> None:
    """Execute one committed outbox message in local mode and persist delivery state."""
    with SessionLocal() as db:
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            set_tenant(db, school_id)
        message = db.scalar(
            select(OutboxMessage)
            .where(
                OutboxMessage.id == message_id,
                OutboxMessage.school_id == school_id,
            )
            .with_for_update()
        )
        if message is None or message.status != "pending":
            return
        message.attempts += 1
        topic = message.topic
        aggregate_id = message.aggregate_id
        execution_round = message.payload.get("round")
        db.commit()

    if topic == "schedule.run":
        from backend.services.scheduling import run_schedule_job

        run_schedule_job(aggregate_id, school_id, execution_round=execution_round)
    elif topic == "report.export":
        from backend.services.reporting import generate_export

        generate_export(aggregate_id, school_id, execution_round=execution_round)
    elif topic == "schedule.published":
        from backend.services.reporting import generate_published_exports

        generate_published_exports(aggregate_id, school_id)
    elif topic == "ai.convert":
        from backend.services.ai_intake import run_ai_conversion

        run_ai_conversion(aggregate_id, school_id, execution_round=execution_round)
    elif topic == "ai.intake":
        from backend.services.ai_session import run_ai_intake_session

        run_ai_intake_session(aggregate_id, school_id, execution_round=execution_round)
    else:
        with SessionLocal() as db:
            message = db.get(OutboxMessage, message_id)
            if message is not None:
                message.status = "ignored"
                db.commit()
        return

    with SessionLocal() as db:
        message = db.scalar(
            select(OutboxMessage)
            .where(
                OutboxMessage.id == message_id,
                OutboxMessage.school_id == school_id,
            )
            .with_for_update()
        )
        if message is not None:
            message.status = "published"
            message.published_at = datetime.now(UTC)
            db.commit()
