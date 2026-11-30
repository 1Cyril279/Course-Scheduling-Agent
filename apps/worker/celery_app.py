from __future__ import annotations

from datetime import UTC, datetime

from celery import Celery
from sqlalchemy import select

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import OutboxMessage, School
from backend.services.ai_intake import run_ai_conversion
from backend.services.ai_session import run_ai_intake_session
from backend.services.reporting import generate_export, generate_published_exports
from backend.services.scheduling import run_schedule_job
from backend.shared.config import get_settings

settings = get_settings()
celery_app = Celery(
    "scheduler",
    broker=settings.redis_url,
    backend=settings.redis_url,
)
celery_app.conf.update(
    task_default_queue="default",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_routes={
        "scheduler.run_schedule_job": {"queue": "scheduler"},
        "scheduler.generate_export": {"queue": "default"},
        "scheduler.generate_published_exports": {"queue": "default"},
        "scheduler.run_ai_conversion": {"queue": "ai"},
        "scheduler.run_ai_intake_session": {"queue": "ai"},
    },
    beat_schedule={
        "cleanup-orphan-exports": {"task": "scheduler.cleanup_exports", "schedule": 86400.0},
        "recover-expired-jobs": {"task": "scheduler.recover_jobs", "schedule": 30.0},
        "publish-outbox": {
            "task": "scheduler.dispatch_outbox",
            "schedule": 2.0,
        },
    },
)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="scheduler.run_schedule_job",
)
def run_schedule_job_task(job_id: str, school_id: str, execution_round: int | None = None) -> None:
    run_schedule_job(job_id, school_id, execution_round=execution_round)


@celery_app.task(name="scheduler.generate_export")  # type: ignore[untyped-decorator]
def generate_export_task(
    export_id: str, school_id: str, execution_round: int | None = None
) -> None:
    generate_export(export_id, school_id, execution_round=execution_round)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="scheduler.generate_published_exports"
)
def generate_published_exports_task(version_id: str, school_id: str) -> None:
    generate_published_exports(version_id, school_id)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="scheduler.run_ai_conversion",
)
def run_ai_conversion_task(job_id: str, school_id: str, execution_round: int | None = None) -> None:
    run_ai_conversion(job_id, school_id, execution_round=execution_round)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="scheduler.run_ai_intake_session",
)
def run_ai_intake_session_task(
    job_id: str, school_id: str, execution_round: int | None = None
) -> None:
    run_ai_intake_session(job_id, school_id, execution_round=execution_round)


@celery_app.task(name="scheduler.dispatch_outbox")  # type: ignore[untyped-decorator]
def dispatch_outbox_task(batch_size: int = 50) -> int:
    """Publish committed outbox records at least once, one school context at a time."""
    with SessionLocal() as root_db:
        school_ids = list(root_db.scalars(select(School.id)))
    published = 0
    for school_id in school_ids:
        with SessionLocal() as db:
            if db.bind is not None and db.bind.dialect.name == "postgresql":
                set_tenant(db, school_id)
            messages = list(
                db.scalars(
                    select(OutboxMessage)
                    .where(
                        OutboxMessage.school_id == school_id,
                        OutboxMessage.status == "pending",
                    )
                    .order_by(OutboxMessage.created_at)
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            )
            for message in messages:
                message.attempts += 1
                if message.topic == "schedule.run":
                    celery_app.send_task(
                        "scheduler.run_schedule_job",
                        args=[message.aggregate_id, school_id],
                        kwargs={"execution_round": message.payload.get("round")},
                        queue="scheduler",
                    )
                elif message.topic == "report.export":
                    celery_app.send_task(
                        "scheduler.generate_export",
                        args=[message.aggregate_id, school_id],
                        kwargs={"execution_round": message.payload.get("round")},
                        queue="default",
                    )
                elif message.topic == "schedule.published":
                    celery_app.send_task(
                        "scheduler.generate_published_exports",
                        args=[message.aggregate_id, school_id],
                        queue="default",
                    )
                elif message.topic == "ai.convert":
                    celery_app.send_task(
                        "scheduler.run_ai_conversion",
                        args=[message.aggregate_id, school_id],
                        kwargs={"execution_round": message.payload.get("round")},
                        queue="ai",
                    )
                elif message.topic == "ai.intake":
                    celery_app.send_task(
                        "scheduler.run_ai_intake_session",
                        args=[message.aggregate_id, school_id],
                        kwargs={"execution_round": message.payload.get("round")},
                        queue="ai",
                    )
                else:
                    message.status = "ignored"
                    continue
                message.status = "published"
                message.published_at = datetime.now(UTC)
                published += 1
            db.commit()
    return published


@celery_app.task(name="scheduler.recover_jobs")  # type: ignore[untyped-decorator]
def recover_jobs_task() -> int:
    from backend.services.job_execution import recover_jobs

    return recover_jobs()


from celery.signals import beat_init, worker_ready, worker_shutdown  # noqa: E402

from backend.services.service_heartbeat import start_heartbeat, stop_heartbeat  # noqa: E402

worker_ready.connect(start_heartbeat, weak=False)
beat_init.connect(start_heartbeat, weak=False)
worker_shutdown.connect(stop_heartbeat, weak=False)


@celery_app.task(name="scheduler.cleanup_exports")  # type: ignore[untyped-decorator]
def cleanup_exports_task() -> int:
    from backend.services.export_cleanup import cleanup_orphan_exports

    return cleanup_orphan_exports()
