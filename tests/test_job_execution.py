from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import (
    AIConversionJob,
    AIProviderProfile,
    AuditLog,
    ExportJob,
    OutboxMessage,
    ScheduleJob,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    Term,
    User,
)
from backend.services.job_execution import (
    CURRENT,
    LeaseLost,
    begin_round,
    claim,
    leased_task,
    recover_jobs,
)
from tests.conftest import write_headers


@pytest.fixture(params=[ScheduleJob, AIConversionJob, ExportJob])
def task(
    request: pytest.FixtureRequest, client: TestClient
) -> Generator[tuple[type, str, str], None, None]:
    model = request.param
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "admin"))
        term = db.scalar(select(Term).where(Term.school_id == user.school_id))
        school = user.school_id
        if model is ScheduleJob:
            plan = SchedulePlan(
                school_id=school, term_id=term.id, name="lease probe", scope={}, created_by=user.id
            )
            db.add(plan)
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
            job = ScheduleJob(
                school_id=school, plan_id=plan.id, snapshot_id=snapshot.id, created_by=user.id
            )
        elif model is AIConversionJob:
            profile = AIProviderProfile(
                school_id=school,
                name="lease provider",
                kind="custom",
                scope="personal",
                owner_user_id=user.id,
                base_url="http://127.0.0.1:9",
                models_url="",
                model="probe",
                created_by=user.id,
                updated_by=user.id,
            )
            db.add(profile)
            db.flush()
            job = AIConversionJob(
                school_id=school,
                term_id=term.id,
                provider_profile_id=profile.id,
                created_by=user.id,
                idempotency_key=uuid4().hex,
                status="analyzing",
                mode="intake_session",
            )
        else:
            version = ScheduleVersion(
                school_id=school,
                term_id=term.id,
                name="lease version",
                created_by=user.id,
                state="draft",
            )
            db.add(version)
            db.flush()
            job = ExportJob(
                school_id=school, version_id=version.id, format="xlsx", created_by=user.id
            )
        dependencies = (
            [snapshot, plan]
            if model is ScheduleJob
            else [profile]
            if model is AIConversionJob
            else [version]
        )
        dependency_keys = [(type(item), item.id) for item in dependencies]
        db.add(job)
        db.commit()
        job_id = job.id
    yield model, job_id, school
    with SessionLocal() as db:
        job = db.get(model, job_id)
        db.execute(delete(OutboxMessage).where(OutboxMessage.aggregate_id == job_id))
        db.delete(job)
        db.flush()
        for dependency_model, dependency_id in dependency_keys:
            db.delete(db.get(dependency_model, dependency_id))
            db.flush()
        db.commit()


def expire(model: type, job_id: str) -> None:
    with SessionLocal() as db:
        job = db.get(model, job_id)
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()


def test_recovery_and_old_worker_fencing(task: tuple[type, str, str]) -> None:
    model, job_id, school = task
    old = claim(model, job_id, school)
    assert old is not None
    assert claim(model, job_id, school) is None
    expire(model, job_id)
    assert recover_jobs() >= 1
    with SessionLocal() as db:
        messages = list(
            db.scalars(select(OutboxMessage).where(OutboxMessage.aggregate_id == job_id))
        )
        assert len(messages) == 1
        job = db.get(model, job_id)
        assert job.recovering
    assert recover_jobs() == 0
    from backend.services.recovery_metrics import recovery_metrics

    # A fresh collector sees the worker's committed recovery, without shared memory.
    metric = f'scheduler_job_recoveries_total{{kind="{model.__tablename__}"}} 1.0'
    assert metric in recovery_metrics().decode()
    assert metric in recovery_metrics().decode()
    new = claim(model, job_id, school)
    assert new is not None and new.token != old.token
    token = CURRENT.set(old)
    try:
        with SessionLocal() as db:
            db.add(
                AuditLog(
                    school_id=school, action="stale.probe", entity_type="probe", trace_id="probe"
                )
            )
            with pytest.raises(LeaseLost):
                db.commit()
            db.rollback()
    finally:
        CURRENT.reset(token)
    with SessionLocal() as db:
        assert db.get(model, job_id).worker_claim == new.token
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action == "stale.probe"))


def test_cancel_and_retry_exhaustion(task: tuple[type, str, str]) -> None:
    model, job_id, school = task
    lease = claim(model, job_id, school)
    assert lease
    with SessionLocal() as db:
        job = db.get(model, job_id)
        job.attempts = 3
        db.commit()
    expire(model, job_id)
    recover_jobs()
    with SessionLocal() as db:
        job = db.get(model, job_id)
        assert job.status == "failed" and job.retryable and job.worker_claim is None
        begin_round(job)
        assert job.attempts == 0 and job.execution_round == 2
        job.status = "analyzing" if model is AIConversionJob else "queued"
        if model is not ExportJob:
            job.cancel_requested = True
        db.commit()
    if model is not ExportJob:
        assert claim(model, job_id, school) is None


def test_completed_task_is_not_redelivered(task: tuple[type, str, str]) -> None:
    model, job_id, school = task
    calls = []

    @leased_task(model)
    def execute(job_id: str, school_id: str) -> None:
        calls.append(job_id)
        with SessionLocal() as db:
            job = db.get(model, job_id)
            job.status = "completed"
            db.commit()

    execute(job_id, school)
    execute(job_id, school)
    assert calls == [job_id]
    with SessionLocal() as db:
        job = db.get(model, job_id)
        assert job.worker_claim is None and job.lease_expires_at is None and job.attempts == 1


def test_manual_retry_checks_csrf_revision_and_idempotency(
    task: tuple[type, str, str],
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, job_id, school = task
    # Inspect durable enqueue without executing the synthetic fixture's payload.
    monkeypatch.setattr("backend.api.job_routes.dispatch_local_outbox", lambda *args: None)
    from backend.api.app import app

    client = TestClient(app)
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    with SessionLocal() as db:
        job = db.get(model, job_id)
        job.status = "failed"
        job.retryable = True
        revision = job.revision
        db.commit()
    kind = {ScheduleJob: "schedule-jobs", AIConversionJob: "ai/jobs", ExportJob: "exports"}[model]
    url = f"/api/v1/{kind}/{job_id}/retry"
    assert (
        client.post(
            url, json={"expected_revision": revision}, headers={"Idempotency-Key": uuid4().hex}
        ).status_code
        == 403
    )
    headers = write_headers(csrf, idempotency_key=uuid4().hex)
    assert (
        client.post(url, json={"expected_revision": revision + 1}, headers=headers).status_code
        == 409
    )
    headers = write_headers(csrf, idempotency_key=uuid4().hex)
    response = client.post(url, json={"expected_revision": revision}, headers=headers)
    assert response.status_code == 200, response.text
    assert "worker_claim" not in response.json()
    duplicate = client.post(url, json={"expected_revision": revision}, headers=headers)
    assert duplicate.status_code == 200, duplicate.text
    with SessionLocal() as db:
        rows = list(db.scalars(select(OutboxMessage).where(OutboxMessage.aggregate_id == job_id)))
        assert len(rows) == 1


def test_delivery_from_previous_round_is_ignored(task: tuple[type, str, str]) -> None:
    model, job_id, school = task
    with SessionLocal() as db:
        job = db.get(model, job_id)
        begin_round(job)
        db.commit()
    assert claim(model, job_id, school, execution_round=1) is None
    assert claim(model, job_id, school, execution_round=2) is not None


def test_heartbeat_keeps_long_task_owned(
    task: tuple[type, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from backend.shared.config import get_settings

    settings = get_settings().model_copy(
        update={"job_heartbeat_seconds": 1, "job_lease_seconds": 3}
    )
    monkeypatch.setattr("backend.services.job_execution.get_settings", lambda: settings)
    model, job_id, school = task

    @leased_task(model)
    def execute(job_id: str, school_id: str) -> None:
        time.sleep(4)
        assert recover_jobs() == 0
        assert claim(model, job_id, school) is None
        with SessionLocal() as db:
            job = db.get(model, job_id)
            job.status = "completed"
            db.commit()

    execute(job_id, school)
    with SessionLocal() as db:
        assert db.get(model, job_id).status == "completed"


def test_0013_upgrade_preserves_records_and_passwords(
    task: tuple[type, str, str], tmp_path
) -> None:
    import os
    import sqlite3
    import subprocess
    from pathlib import Path

    from backend.infrastructure.database import engine

    model, job_id, school = task
    with SessionLocal() as db:
        job = db.get(model, job_id)
        job.status = "analyzing" if model is AIConversionJob else "running"
        job.worker_claim = str(uuid4())
        db.commit()
        expected_users = [(u.id, u.password_hash) for u in db.scalars(select(User))]
    target = tmp_path / "upgrade.db"
    with sqlite3.connect(engine.url.database) as source, sqlite3.connect(target) as destination:
        source.backup(destination)
    project = Path(__file__).resolve().parents[1]
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{target}", "PYTHONPATH": str(project)}
    for arguments in (
        ["stamp", "head"],
        ["downgrade", "0013_teacher_published_permissions"],
        ["upgrade", "head"],
    ):
        result = subprocess.run(
            [str(project / ".venv/bin/python"), "-m", "alembic", *arguments],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    with sqlite3.connect(target) as db:
        assert sorted(db.execute("SELECT id,password_hash FROM users").fetchall()) == sorted(
            expected_users
        )
        row = db.execute(
            f"SELECT worker_claim,lease_expires_at,recovering FROM {model.__tablename__} "
            "WHERE id=?",
            (job_id,),
        ).fetchone()
        assert row[0] is None and row[1] is not None and row[2] == 1


def test_native_thread_callback_retains_session_fence(task: tuple[type, str, str]) -> None:
    import threading

    model, job_id, school = task
    lease = claim(model, job_id, school)
    assert lease
    db = SessionLocal()
    token = CURRENT.set(lease)
    try:
        db.get(model, job_id)  # Bind lease to the Session before the native callback.
    finally:
        CURRENT.reset(token)
    expire(model, job_id)
    recover_jobs()
    assert claim(model, job_id, school)
    failures = []

    def callback() -> None:
        assert CURRENT.get() is None
        db.add(
            AuditLog(school_id=school, action="native.stale", entity_type="probe", trace_id="probe")
        )
        try:
            db.commit()
        except LeaseLost:
            failures.append("fenced")
            db.rollback()

    thread = threading.Thread(target=callback)
    thread.start()
    thread.join(timeout=5)
    db.close()
    assert failures == ["fenced"]
