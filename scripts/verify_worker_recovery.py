"""Real Celery SIGKILL drill with synthetic payloads and a new temporary SQLite database.

Use a dedicated test Redis. No application database or external AI/storage is touched.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-url", required=True, help="Dedicated test Redis URL")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    folder = Path(tempfile.mkdtemp(prefix="scheduler-celery-drill-"))
    os.environ.update(
        APP_ENV="test",
        SEED_DEMO="false",
        USE_CELERY="true",
        DATABASE_URL=f"sqlite:///{folder / 'test.db'}",
        REDIS_URL=args.redis_url,
        OBJECT_STORAGE_DRIVER="local",
        LOCAL_STORAGE_ROOT=str(folder / "storage"),
        SCHEDULER_RECOVERY_PROBE="isolated",
        JOB_LEASE_SECONDS="30",
        JOB_HEARTBEAT_SECONDS="5",
        PYTHONPATH=str(root),
    )
    from sqlalchemy import func, select

    from backend.infrastructure.database import SessionLocal, create_schema
    from backend.infrastructure.models import (
        AIConversionJob,
        AIProviderProfile,
        AuditLog,
        ExportJob,
        ScheduleJob,
        SchedulePlan,
        ScheduleSnapshot,
        ScheduleVersion,
        Term,
        User,
    )
    from backend.services.job_execution import CURRENT, LeaseLost, claim, recover_jobs
    from scripts.bootstrap_school import bootstrap
    from scripts.recovery_probe_tasks import celery_app

    create_schema()
    school = str(uuid4())
    with SessionLocal.begin() as db:
        bootstrap(db, school, "Isolated recovery drill", "probe-admin", uuid4().hex)
        user = db.scalar(select(User).where(User.school_id == school))
        term = Term(
            school_id=school,
            academic_year="probe",
            semester="1",
            starts_on=date.today(),
            ends_on=date.today(),
        )
        db.add(term)
        db.flush()
        plan = SchedulePlan(school_id=school, term_id=term.id, name="probe", created_by=user.id)
        version = ScheduleVersion(
            school_id=school, term_id=term.id, name="probe", created_by=user.id
        )
        profile = AIProviderProfile(
            school_id=school,
            name="probe",
            kind="custom",
            scope="personal",
            owner_user_id=user.id,
            base_url="http://127.0.0.1:9",
            models_url="",
            model="probe",
            created_by=user.id,
            updated_by=user.id,
        )
        db.add_all([plan, version, profile])
        db.flush()
        snapshot = ScheduleSnapshot(
            school_id=school,
            term_id=term.id,
            plan_id=plan.id,
            data_version=1,
            rule_version=1,
            input_hash=uuid4().hex,
            payload={},
        )
        db.add(snapshot)
        db.flush()
        jobs = {
            "schedule": ScheduleJob(
                school_id=school, plan_id=plan.id, snapshot_id=snapshot.id, created_by=user.id
            ),
            "ai": AIConversionJob(
                school_id=school,
                term_id=term.id,
                provider_profile_id=profile.id,
                created_by=user.id,
                idempotency_key=uuid4().hex,
                status="analyzing",
                mode="intake_session",
            ),
            "export": ExportJob(
                school_id=school, version_id=version.id, format="xlsx", created_by=user.id
            ),
        }
        db.add_all(jobs.values())
        db.flush()
        keys = [(kind, type(job), job.id) for kind, job in jobs.items()]
    queue = "probe-" + uuid4().hex
    log = (folder / "worker.log").open("w")
    worker = None

    def start():
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "scripts.recovery_probe_tasks:celery_app",
                "worker",
                "--pool=prefork",
                "--concurrency=1",
                "-Q",
                queue,
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
            ],
            cwd=root,
            env=os.environ.copy(),
            stdout=log,
            stderr=log,
            start_new_session=True,
        )

    def wait_for(model, job_id, predicate):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                if predicate(db.get(model, job_id)):
                    return
            if worker.poll() is not None:
                raise RuntimeError(f"Probe worker exited; inspect {folder / 'worker.log'}")
            time.sleep(0.2)
        raise RuntimeError(f"Probe timeout; inspect {folder / 'worker.log'}")

    try:
        for kind, model, job_id in keys:
            worker = start()
            celery_app.send_task(
                "scheduler.probe_execution", args=[kind, job_id, school], queue=queue
            )
            wait_for(model, job_id, lambda job: job.worker_claim is not None)
            with SessionLocal() as db:
                old_token = db.get(model, job_id).worker_claim
            os.killpg(worker.pid, signal.SIGKILL)
            worker.wait(timeout=10)
            # Fast-forward the database clock after SIGKILL; production waits for expiry.
            with SessionLocal.begin() as db:
                db.get(model, job_id).lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            assert recover_jobs() == 1
            new = claim(model, job_id, school)
            assert new is not None and new.token != old_token
            # Release the probe claim; the replacement Celery worker performs the next attempt.
            with SessionLocal.begin() as db:
                job = db.get(model, job_id)
                job.worker_claim = None
                job.attempts -= 1
            worker = start()
            celery_app.send_task(
                "scheduler.probe_execution", args=[kind, job_id, school], queue=queue
            )
            wait_for(model, job_id, lambda job: job.status == "completed")
            celery_app.send_task(
                "scheduler.probe_execution", args=[kind, job_id, school], queue=queue
            )
            time.sleep(0.5)
            with SessionLocal() as db:
                assert (
                    db.scalar(select(func.count(AuditLog.id)).where(AuditLog.entity_id == job_id))
                    == 1
                )
            from backend.services.job_execution import Lease

            stale = CURRENT.set(Lease(model, job_id, school, old_token))
            try:
                with SessionLocal() as db:
                    db.add(
                        AuditLog(
                            school_id=school,
                            action="probe.stale",
                            entity_type=kind,
                            trace_id="probe",
                        )
                    )
                    try:
                        db.commit()
                    except LeaseLost:
                        db.rollback()
                    else:
                        raise AssertionError("Stale token committed")
            finally:
                CURRENT.reset(stale)
            worker.terminate()
            worker.wait(timeout=10)
            print(f"{kind}: real Celery SIGKILL/recovery/duplicate delivery/fencing passed")
        print(f"CELERY_RECOVERY_PASSED; synthetic payloads, SQLite; logs: {folder}")
    finally:
        if worker and worker.poll() is None:
            os.killpg(worker.pid, signal.SIGKILL)
            worker.wait(timeout=10)
        log.close()


if __name__ == "__main__":
    main()
