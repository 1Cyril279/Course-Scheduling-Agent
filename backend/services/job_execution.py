"""Database leases, fenced commits and durable recovery shared by all workers."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import ParamSpec, TypeVar, cast

from sqlalchemy import event, or_, select, update
from sqlalchemy.orm import Session

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import (
    AIConsentRecord,
    AIConversionJob,
    ExportJob,
    ScheduleJob,
    School,
)
from backend.shared.config import get_settings
from backend.shared.errors import DomainError
from backend.shared.ids import new_id

P = ParamSpec("P")
R = TypeVar("R")
Job = ScheduleJob | AIConversionJob | ExportJob
JobType = type[ScheduleJob] | type[AIConversionJob] | type[ExportJob]
logger = logging.getLogger(__name__)
TRANSIENT_CODES = {
    "ai.upstream_unreachable",
    "ai.upstream_unavailable",
    "ai.upstream_timeout",
    "ai.rate_limited",
    "ai.upstream_rate_limited",
    "job.worker_lost",
    "job.infrastructure_error",
}


class LeaseLost(RuntimeError):
    pass


@dataclass(frozen=True)
class Lease:
    model: JobType
    job_id: str
    school_id: str
    token: str


CURRENT: ContextVar[Lease | None] = ContextVar("job_execution", default=None)


def current_token() -> str:
    lease = CURRENT.get()
    if lease is None:
        raise RuntimeError("job execution requires a lease")
    return lease.token


def _now() -> datetime:
    return datetime.now(UTC)


def executable(job: Job) -> bool:
    if getattr(job, "cancel_requested", False):
        return False
    if isinstance(job, AIConversionJob):
        if job.mode == "intake_session":
            return job.status in {"analyzing", "structuring"}
        return job.status in {"created", "extracting", "structuring", "validating"}
    return job.status in {"queued", "running"}


def topic(job: Job) -> str:
    if isinstance(job, ScheduleJob):
        return "schedule.run"
    if isinstance(job, ExportJob):
        return "report.export"
    return "ai.intake" if job.mode == "intake_session" else "ai.convert"


def begin_round(job: Job) -> None:
    job.execution_round = (job.execution_round or 1) + 1
    job.attempts = 0
    job.retryable = False
    job.recovering = False
    job.worker_claim = None
    job.lease_expires_at = None


def claim(
    model: JobType, job_id: str, school_id: str | None, execution_round: int | None = None
) -> Lease | None:
    now = _now()
    with SessionLocal() as db:
        if school_id:
            set_tenant(db, school_id)
        job = cast(Job | None, db.get(model, job_id))
        if job is None or (school_id and job.school_id != school_id):
            return None
        if execution_round is not None and job.execution_round != execution_round:
            return None
        eligible = executable(job)
        if isinstance(job, AIConversionJob) and job.mode == "conversion":
            if job.status == "awaiting_consent":
                eligible = (
                    db.scalar(select(AIConsentRecord.id).where(AIConsentRecord.job_id == job.id))
                    is not None
                )
            elif job.status == "needs_clarification":
                eligible = True
        if not eligible:
            return None
        if job.attempts >= get_settings().job_max_attempts:
            return None
        token = new_id()
        claimed = db.scalar(
            update(model)
            .where(
                model.id == job.id,
                model.school_id == job.school_id,
                model.status == job.status,
                model.execution_round == job.execution_round,
                model.attempts == job.attempts,
                or_(model.worker_claim.is_(None), model.lease_expires_at <= now),
            )
            .values(
                worker_claim=token,
                heartbeat_at=now,
                lease_expires_at=now + timedelta(seconds=get_settings().job_lease_seconds),
                attempts=model.attempts + 1,
                retryable=False,
            )
            .returning(model.id)
            .execution_options(synchronize_session=False)
        )
        if claimed is None:
            return None
        db.commit()
        return Lease(model, job.id, job.school_id, token)


def fence(db: Session) -> None:
    lease = CURRENT.get() or db.info.get("execution_lease")
    if lease is None or db.info.get("lease_maintenance"):
        return
    # Compare-and-update locks the task row before any associated writes flush.
    with db.no_autoflush:
        set_tenant(db, lease.school_id)
        valid = db.scalar(
            update(lease.model)
            .where(
                lease.model.id == lease.job_id,
                lease.model.school_id == lease.school_id,
                lease.model.worker_claim == lease.token,
                lease.model.lease_expires_at > _now(),
                *(
                    ()
                    if lease.model is ExportJob
                    else (cast(type[ScheduleJob], lease.model).cancel_requested.is_(False),)
                ),
            )
            .values(heartbeat_at=_now())
            .returning(lease.model.id)
            .execution_options(synchronize_session=False)
        )
    if valid is None:
        raise LeaseLost("worker lease expired or replaced")


@event.listens_for(Session, "after_begin")
def _capture_execution_lease(db: Session, transaction: object, connection: object) -> None:
    # CP-SAT progress callbacks can run in a native-created Python thread.
    # Their existing Session retains the lease even without that thread's ContextVar.
    lease = CURRENT.get()
    if lease is not None:
        db.info["execution_lease"] = lease


@event.listens_for(Session, "before_flush")
def _fence_flush(db: Session, context: object, instances: object) -> None:
    fence(db)


@event.listens_for(Session, "before_commit")
def _fence_commit(db: Session) -> None:
    fence(db)


def _heartbeat(lease: Lease, stop: threading.Event) -> None:
    while not stop.wait(get_settings().job_heartbeat_seconds):
        try:
            with SessionLocal() as db:
                set_tenant(db, lease.school_id)
                now = _now()
                result = db.scalar(
                    update(lease.model)
                    .where(
                        lease.model.id == lease.job_id,
                        lease.model.worker_claim == lease.token,
                        lease.model.lease_expires_at > now,
                    )
                    .values(
                        heartbeat_at=now,
                        lease_expires_at=now + timedelta(seconds=get_settings().job_lease_seconds),
                    )
                    .returning(lease.model.id)
                )
                db.commit()
                if result is None:
                    return
        except Exception:
            # Lease eventually expires if infrastructure remains unavailable.
            logger.warning("job_heartbeat_failed", extra={"job_id": lease.job_id})


def leased_task(model: JobType) -> Callable[[Callable[P, R]], Callable[P, R | None]]:
    def decorate(fn: Callable[P, R]) -> Callable[P, R | None]:
        @wraps(fn)
        def run(*args: P.args, **kwargs: P.kwargs) -> R | None:
            job_id = str(args[0] if args else kwargs["job_id"])
            school_id = args[1] if len(args) > 1 else kwargs.get("school_id")
            lease = claim(
                model,
                job_id,
                str(school_id) if school_id else None,
                cast(int | None, kwargs.get("execution_round")),
            )
            if lease is None:
                return None
            context_token = CURRENT.set(lease)
            stop = threading.Event()
            heart = threading.Thread(target=_heartbeat, args=(lease, stop), daemon=True)
            heart.start()
            failure: Exception | None = None
            try:
                return fn(*args, **kwargs)
            except LeaseLost:
                return None
            except Exception as exc:
                failure = exc
                raise
            finally:
                stop.set()
                heart.join(timeout=2)
                CURRENT.reset(context_token)
                _release(lease, failure)

        return run

    return decorate


def is_transient_failure(error: Exception) -> bool:
    import httpx
    from botocore.exceptions import ConnectionError as StorageConnectionError
    from botocore.exceptions import ReadTimeoutError
    from sqlalchemy.exc import OperationalError

    return isinstance(
        error,
        (
            OperationalError,
            ConnectionError,
            TimeoutError,
            StorageConnectionError,
            ReadTimeoutError,
            httpx.TransportError,
        ),
    )


def _release(lease: Lease, failure: Exception | None) -> None:
    try:
        with SessionLocal() as db:
            set_tenant(db, lease.school_id)
            job = cast(
                Job | None,
                db.scalar(
                    select(lease.model)
                    .where(
                        lease.model.id == lease.job_id,
                        lease.model.worker_claim == lease.token,
                        lease.model.lease_expires_at > _now(),
                    )
                    .with_for_update()
                ),
            )
            if job is None:
                return
            if getattr(job, "cancel_requested", False):
                job.status = "cancelled"
            elif job.status == "failed":
                error = job.error if isinstance(job.error, dict) else {}
                job.retryable = bool(job.retryable or error.get("code") in TRANSIENT_CODES)
                if failure is not None:
                    job.retryable = is_transient_failure(failure)
            elif failure is not None and executable(job):
                job.status = "failed"
                job.retryable = is_transient_failure(failure)
                job.error = (
                    "任务基础设施异常"
                    if isinstance(job, ExportJob)
                    else {"code": "job.infrastructure_error", "title": "任务基础设施异常"}
                )
            job.worker_claim = None
            job.recovering = False
            job.lease_expires_at = (
                _now() + timedelta(seconds=30) if job.status == "failed" and job.retryable else None
            )
            db.commit()
    except Exception:
        # Do not replace the original error; the existing lease is recoverable.
        logger.warning("job_release_failed", extra={"job_id": lease.job_id})


def reset_for_retry(job: Job) -> None:
    if isinstance(job, AIConversionJob):
        job.status = "analyzing" if job.mode == "intake_session" else "created"
    else:
        job.status = "queued"
    job.error = None
    job.recovering = True
    job.worker_claim = None
    job.lease_expires_at = None
    job.revision += 1
    if not isinstance(job, ExportJob):
        job.stage = "正在恢复任务"


def retry_job(db: Session, job: Job, expected_revision: int) -> None:
    if job.revision != expected_revision or job.status != "failed" or not job.retryable:
        raise DomainError("job.retry_conflict", "任务状态已变化或不能重试，请刷新", status=409)
    begin_round(job)
    reset_for_retry(job)
    from backend.services.audit import enqueue_outbox

    enqueue_outbox(
        db,
        school_id=job.school_id,
        topic=topic(job),
        aggregate_id=job.id,
        payload={"round": job.execution_round, "manual_retry": True},
    )


def recover_jobs() -> int:
    from backend.services.audit import enqueue_outbox

    recovered = 0
    with SessionLocal() as root:
        schools = list(root.scalars(select(School.id)))
    for school_id in schools:
        for model in (ScheduleJob, AIConversionJob, ExportJob):
            with SessionLocal() as db:
                set_tenant(db, school_id)
                jobs = cast(
                    list[Job],
                    list(
                        db.scalars(
                            select(model)
                            .where(
                                model.school_id == school_id,
                                model.lease_expires_at <= _now(),
                            )
                            .with_for_update(skip_locked=True)
                        )
                    ),
                )
                for job in jobs:
                    if getattr(job, "cancel_requested", False):
                        job.status = "cancelled"
                        job.recovering = False
                        job.retryable = False
                        job.worker_claim = None
                        job.lease_expires_at = None
                        continue
                    if not (executable(job) or (job.status == "failed" and job.retryable)):
                        job.lease_expires_at = None
                        job.worker_claim = None
                        job.recovering = False
                        continue
                    if job.attempts >= get_settings().job_max_attempts:
                        job.status = "failed"
                        job.retryable = True
                        job.recovering = False
                        job.worker_claim = None
                        job.lease_expires_at = None
                        job.error = (
                            "任务中断次数超过限制，请人工重试"
                            if isinstance(job, ExportJob)
                            else {"code": "job.worker_lost", "title": "任务多次中断，请人工重试"}
                        )
                        job.revision += 1
                        continue
                    reset_for_retry(job)
                    enqueue_outbox(
                        db,
                        school_id=school_id,
                        topic=topic(job),
                        aggregate_id=job.id,
                        payload={"recovery": True},
                    )
                    recovered += 1
                db.commit()
    return recovered
