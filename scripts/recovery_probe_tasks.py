"""Synthetic payloads for isolated Celery lease fault injection; never production tasks."""

from __future__ import annotations

import os
import time

from celery import Celery

if os.environ.get("SCHEDULER_RECOVERY_PROBE") != "isolated":
    raise RuntimeError("Recovery probes require the isolated test launcher")

from backend.infrastructure.database import SessionLocal  # noqa: E402
from backend.infrastructure.models import (  # noqa: E402
    AIConversionJob,
    AuditLog,
    ExportJob,
    ScheduleJob,
)
from backend.services.job_execution import leased_task  # noqa: E402

MODELS = {"schedule": ScheduleJob, "ai": AIConversionJob, "export": ExportJob}
celery_app = Celery("lease-probe", broker=os.environ["REDIS_URL"])
celery_app.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1
)


@celery_app.task(name="scheduler.probe_execution")
def execute(kind: str, job_id: str, school_id: str) -> None:
    model = MODELS[kind]

    @leased_task(model)
    def payload(job_id: str, school_id: str) -> None:
        with SessionLocal() as db:
            first = db.get(model, job_id).attempts == 1
        # Wait long enough to kill the first real worker during execution.
        if first:
            time.sleep(120)
        with SessionLocal() as db:
            job = db.get(model, job_id)
            job.status = "completed"
            db.add(
                AuditLog(
                    school_id=school_id,
                    action="probe.completed",
                    entity_type=kind,
                    entity_id=job_id,
                    trace_id="isolated",
                )
            )
            db.commit()

    payload(job_id, school_id)
