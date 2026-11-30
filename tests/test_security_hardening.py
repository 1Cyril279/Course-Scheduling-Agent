from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.security import hash_password
from backend.infrastructure.database import SessionLocal, create_schema
from backend.infrastructure.models import (
    AccountRole,
    AdminClass,
    ScheduleEntry,
    ScheduleVersion,
    Student,
    Teacher,
    User,
)
from backend.services.seed import seed_development_data
from backend.shared.config import Settings
from tests.conftest import write_headers

SAFE_PRODUCTION = {
    "app_env": "production",
    "seed_demo": False,
    "bootstrap_admin_password": "unique-production-password",
    "app_secret": "a" * 40,
    "cookie_secure": True,
    "ai_credential_master_key": "production-ai-credential-key",
    "object_storage_access_key": "production-storage-user",
    "object_storage_secret_key": "production-storage-secret",
}


def _ensure_schedule_version(
    client: TestClient,
    *,
    csrf_token: str,
    term_id: str,
) -> str:
    versions = client.get(f"/api/v1/schedule-versions?term_id={term_id}").json()
    if versions:
        return str(versions[0]["id"])
    plan = client.post(
        "/api/v1/schedule-plans",
        json={
            "term_id": term_id,
            "name": "权限测试排课方案",
            "scope": {"type": "grade", "grades": ["高一"]},
            "profile": "balanced",
        },
        headers=write_headers(csrf_token),
    )
    assert plan.status_code == 200, plan.text
    job = client.post(
        f"/api/v1/schedule-jobs?plan_id={plan.json()['id']}",
        headers=write_headers(
            csrf_token,
            idempotency_key=f"security-schedule-{uuid4()}",
        ),
    )
    assert job.status_code == 200, job.text
    completed = client.get(f"/api/v1/schedule-jobs/{job.json()['id']}")
    assert completed.status_code == 200, completed.text
    assert completed.json()["result_version_id"]
    return str(completed.json()["result_version_id"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seed_demo", True),
        ("bootstrap_admin_password", "admin123"),
        ("app_secret", "development-secret-change-before-production"),
        ("cookie_secure", False),
        ("ai_credential_master_key", ""),
        ("object_storage_access_key", "scheduler"),
        ("object_storage_secret_key", "replace-me"),
    ],
)
def test_production_rejects_each_dangerous_default(field: str, value: object) -> None:
    values = {**SAFE_PRODUCTION, field: value}
    with pytest.raises(ValueError, match="unsafe production configuration"):
        Settings(_env_file=None, **values)


def test_production_seed_does_not_create_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_schema()
    settings = Settings(_env_file=None, **SAFE_PRODUCTION)
    monkeypatch.setattr("backend.services.seed.get_settings", lambda: settings)
    with SessionLocal() as db:
        before = db.query(User).count()
        seed_development_data(db)
        assert db.query(User).count() == before
        db.rollback()


def test_teacher_only_receives_own_schedule(
    client: TestClient,
) -> None:
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert admin_login.status_code == 200
    admin = admin_login.json()
    term = client.get("/api/v1/terms").json()[0]
    version_id = _ensure_schedule_version(
        client,
        csrf_token=admin["csrf_token"],
        term_id=term["id"],
    )
    version = client.get(f"/api/v1/schedule-versions/{version_id}").json()
    teacher_id = version["entries"][0]["teacher_id"]
    username = f"teacher-{uuid4().hex[:8]}"
    with SessionLocal() as db:
        teacher = db.get(Teacher, teacher_id)
        assert teacher is not None
        original = db.get(ScheduleVersion, version_id)
        published = ScheduleVersion(
            **{
                column.name: getattr(original, column.name)
                for column in ScheduleVersion.__table__.columns
                if column.name not in {"id", "created_at", "updated_at"}
            }
        )
        published.state = "published"
        db.add(published)
        db.flush()
        for item in db.query(ScheduleEntry).filter(ScheduleEntry.version_id == version_id):
            copied = ScheduleEntry(
                **{
                    column.name: getattr(item, column.name)
                    for column in ScheduleEntry.__table__.columns
                    if column.name not in {"id", "created_at", "updated_at"}
                }
            )
            copied.version_id = published.id
            db.add(copied)
        restricted = AccountRole(
            school_id=admin["school_id"],
            name=f"仅本人-{uuid4().hex[:8]}",
            base_role="teacher",
            permissions=["schedule.view.own"],
            built_in=False,
        )
        db.add(restricted)
        db.flush()
        db.add(
            User(
                school_id=admin["school_id"],
                username=username,
                display_name="教师权限测试",
                role_id=restricted.id,
                role="teacher",
                password_hash=hash_password("teacher-password"),
                teacher_id=teacher.id,
            )
        )
        db.commit()

    login = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": "teacher-password",
            "school_id": admin["school_id"],
        },
    )
    assert login.status_code == 200
    teacher_csrf = login.json()["csrf_token"]
    visible_versions = client.get(f"/api/v1/schedule-versions?term_id={term['id']}")
    assert visible_versions.status_code == 200
    assert visible_versions.json()
    visible = client.get(f"/api/v1/schedule-versions/{visible_versions.json()[0]['id']}")
    assert visible.status_code == 200
    assert visible.json()["entries"]
    assert {entry["teacher_id"] for entry in visible.json()["entries"]} == {teacher_id}
    assert "student_ids" not in visible.text
    assert client.get("/api/v1/students").status_code == 403
    assert (
        client.get(f"/api/v1/schedule-versions/{visible.json()['id']}/conflicts").status_code == 403
    )
    assert (
        client.post(
            f"/api/v1/schedule-versions/{visible.json()['id']}/move-preview",
            json={
                "entry_id": visible.json()["entries"][0]["id"],
                "day": visible.json()["entries"][0]["day"],
                "period_id": visible.json()["entries"][0]["period_id"],
            },
            headers=write_headers(teacher_csrf),
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/schedule-plans",
            json={
                "term_id": term["id"],
                "name": "教师不得排课",
                "scope": {"type": "grade", "grades": ["高一"]},
                "profile": "balanced",
            },
            headers=write_headers(teacher_csrf),
        ).status_code
        == 403
    )

    restore = client.post(
        "/api/v1/auth/login",
        json={
            "username": "admin",
            "password": "admin123",
            "school_id": admin["school_id"],
        },
    )
    assert restore.status_code == 200


def test_grade_scheduler_cannot_cross_grade_scope(client: TestClient) -> None:
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert admin_login.status_code == 200
    admin = admin_login.json()
    term = client.get("/api/v1/terms").json()[0]
    username = f"grade-{uuid4().hex[:8]}"
    hidden_student_no = f"HIDDEN-{uuid4().hex[:8]}"
    with SessionLocal() as db:
        hidden_class = AdminClass(
            school_id=admin["school_id"],
            term_id=term["id"],
            name=f"高二权限测试班-{uuid4().hex[:6]}",
            grade="高二",
            student_count=1,
        )
        db.add(hidden_class)
        db.flush()
        db.add(
            Student(
                school_id=admin["school_id"],
                student_no=hidden_student_no,
                name="不可见学生",
                admin_class_id=hidden_class.id,
            )
        )
        db.add(
            User(
                school_id=admin["school_id"],
                username=username,
                display_name="年级权限测试",
                role="grade_scheduler",
                grade_scope=["高一"],
                password_hash=hash_password("grade-password"),
            )
        )
        db.commit()

    admin_csrf = admin["csrf_token"]
    hidden_plan = client.post(
        "/api/v1/schedule-plans",
        json={
            "term_id": term["id"],
            "name": "高二越权排课方案",
            "scope": {"type": "grade", "grades": ["高二"]},
            "profile": "balanced",
        },
        headers=write_headers(admin_csrf),
    )
    assert hidden_plan.status_code == 200
    _ensure_schedule_version(
        client,
        csrf_token=admin["csrf_token"],
        term_id=term["id"],
    )

    login = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": "grade-password",
            "school_id": admin["school_id"],
        },
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    classes = client.get(f"/api/v1/admin-classes?term_id={term['id']}")
    assert classes.status_code == 200
    assert {item["grade"] for item in classes.json()} <= {"高一"}
    students = client.get(f"/api/v1/students?term_id={term['id']}")
    assert students.status_code == 200
    assert hidden_student_no not in students.text
    forbidden = client.post(
        "/api/v1/admin-classes",
        json={
            "term_id": term["id"],
            "name": "越权班级",
            "grade": "高二",
            "class_type": "普通班",
            "student_count": 0,
        },
        headers=write_headers(csrf),
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "auth.grade_forbidden"
    forbidden_job = client.post(
        f"/api/v1/schedule-jobs?plan_id={hidden_plan.json()['id']}",
        headers=write_headers(csrf, idempotency_key=f"forbidden-job-{uuid4()}"),
    )
    assert forbidden_job.status_code == 403
    assert forbidden_job.json()["code"] == "auth.grade_forbidden"

    versions = client.get(f"/api/v1/schedule-versions?term_id={term['id']}").json()
    assert versions
    scoped_export = client.post(
        "/api/v1/exports",
        json={
            "version_id": versions[0]["id"],
            "format": "xlsx",
            "scope": {"type": "all"},
        },
        headers=write_headers(csrf, idempotency_key=f"grade-export-{uuid4()}"),
    )
    assert scoped_export.status_code == 200
    assert scoped_export.json()["scope"] == {"type": "grade", "grades": ["高一"]}
