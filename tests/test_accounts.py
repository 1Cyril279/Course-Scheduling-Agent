from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api.app import app
from backend.api.security import hash_password
from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import AdminClass, School, Student, Teacher, Term, User
from backend.services.access_policy import ROLE_PERMISSIONS, ensure_builtin_roles

PASSWORD = "account-tests-password-2026"


@dataclass
class Accounts:
    admin: TestClient
    school_id: str
    admin_id: str
    roles: dict[str, str]
    teacher_id: str
    term_id: str

    def headers(self, client: TestClient | None = None) -> dict[str, str]:
        source = client or self.admin
        return {"X-CSRF-Token": source.cookies.get("scheduler_csrf", "")}

    def create(self, username: str, role: str = "teacher", **fields: object) -> dict:
        response = self.admin.post(
            "/api/v1/users",
            json={
                "username": username,
                "display_name": username,
                "role_id": self.roles.get(role, role),
                **fields,
            },
            headers=self.headers(),
        )
        assert response.status_code == 201, response.text
        return response.json()

    def login(self, username: str, password: str) -> TestClient:
        client = TestClient(app)
        response = client.post(
            "/api/v1/auth/login",
            json={
                "username": username,
                "password": password,
                "school_id": self.school_id,
            },
        )
        assert response.status_code == 200, response.text
        return client

    def activate(self, credentials: dict) -> TestClient:
        client = self.login(credentials["user"]["username"], credentials["temporary_password"])
        response = client.post(
            "/api/v1/auth/password",
            json={
                "current_password": credentials["temporary_password"],
                "new_password": PASSWORD,
            },
            headers=self.headers(client),
        )
        assert response.status_code == 200, response.text
        return client

    def role(
        self, name: str, base: str, permissions: list[str], client: TestClient | None = None
    ) -> dict:
        source = client or self.admin
        response = source.post(
            "/api/v1/account-roles",
            json={
                "name": name,
                "base_role": base,
                "permissions": permissions,
            },
            headers=self.headers(source),
        )
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def accounts(client: TestClient) -> Accounts:
    # Each test owns its school and sessions; existing test/demo accounts are untouched.
    with SessionLocal() as db:
        school = School(name=f"账号测试-{uuid4().hex[:8]}")
        db.add(school)
        db.flush()
        roles = ensure_builtin_roles(db, school.id)
        admin = User(
            school_id=school.id,
            username="owner",
            display_name="校管理员",
            role="system_admin",
            role_id=roles["system_admin"].id,
            password_hash=hash_password(PASSWORD),
        )
        teacher = Teacher(
            school_id=school.id,
            employee_no="T-1",
            name="跨年级教师",
            subject_code="CHN",
            grade_ids=["高一", "高二"],
            source_profile={"student_name": "学生敏感样例"},
        )
        term = Term(
            school_id=school.id,
            academic_year="2026-2027",
            semester="秋季",
            starts_on=date(2026, 9, 1),
            ends_on=date(2027, 1, 31),
            active=True,
        )
        db.add_all([admin, teacher, term])
        db.flush()
        klass = AdminClass(school_id=school.id, term_id=term.id, name="高一1班", grade="高一")
        db.add(klass)
        db.flush()
        db.add(
            Student(
                school_id=school.id,
                student_no="s-secret",
                name="学生敏感样例",
                admin_class_id=klass.id,
                special_tags=["敏感标签"],
            )
        )
        db.commit()
        data = Accounts(
            TestClient(app),
            school.id,
            admin.id,
            {key: role.id for key, role in roles.items()},
            teacher.id,
            term.id,
        )
    response = data.admin.post(
        "/api/v1/auth/login",
        json={
            "username": "owner",
            "password": PASSWORD,
            "school_id": data.school_id,
        },
    )
    assert response.status_code == 200
    return data


def test_temporary_password_is_restricted_and_rotates_sessions(accounts: Accounts) -> None:
    credentials = accounts.create("first", teacher_id=accounts.teacher_id)
    assert len(credentials["temporary_password"]) >= 12
    client = accounts.login("first", credentials["temporary_password"])
    original_token = client.cookies.get("scheduler_session")
    me = client.get("/api/v1/me").json()
    assert me["must_change_password"] and me["role_name"] == "教师"
    for path in ("/api/v1/terms", "/api/v1/dashboard", "/api/v1/users", "/api/v1/account-roles"):
        denied = client.get(path)
        assert denied.status_code == 403
        assert denied.json()["code"] == "auth.password_change_required"
    payload = {"current_password": credentials["temporary_password"], "new_password": PASSWORD}
    assert client.post("/api/v1/auth/password", json=payload).status_code == 403
    assert (
        client.post(
            "/api/v1/auth/password",
            json={**payload, "new_password": "short"},
            headers=accounts.headers(client),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/auth/password",
            json={**payload, "current_password": "wrong"},
            headers=accounts.headers(client),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/auth/password",
            json={**payload, "new_password": payload["current_password"]},
            headers=accounts.headers(client),
        ).status_code
        == 422
    )
    changed = client.post("/api/v1/auth/password", json=payload, headers=accounts.headers(client))
    assert changed.status_code == 200
    assert not changed.json()["must_change_password"]
    assert client.cookies.get("scheduler_session") != original_token
    old = TestClient(app)
    old.cookies.set("scheduler_session", original_token or "")
    assert old.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/terms").status_code == 200
    bad = client.post(
        "/api/v1/auth/login",
        json={
            "username": "first",
            "password": credentials["temporary_password"],
            "school_id": accounts.school_id,
        },
    )
    assert bad.status_code == 401
    listed = accounts.admin.get("/api/v1/users").text
    logs = accounts.admin.get("/api/v1/account-audit").text
    for content in (listed, logs):
        assert credentials["temporary_password"] not in content and PASSWORD not in content
        assert "password_hash" not in content and "csrf_token" not in content


def test_academic_admin_can_manage_only_lower_accounts_and_roles(accounts: Accounts) -> None:
    academic = accounts.activate(accounts.create("academic", "academic_admin"))
    role = accounts.role(
        "年级只读", "grade_scheduler", ["data.view", "schedule.view.all"], academic
    )
    result = academic.post(
        "/api/v1/users",
        json={
            "username": "grade",
            "display_name": "年级",
            "role_id": role["id"],
            "grade_scope": ["高一"],
        },
        headers=accounts.headers(academic),
    )
    assert result.status_code == 201
    teacher = academic.post(
        "/api/v1/users",
        json={
            "username": "managed-teacher",
            "display_name": "教师",
            "role_id": accounts.roles["teacher"],
        },
        headers=accounts.headers(academic),
    )
    assert teacher.status_code == 201, teacher.text
    assert academic.get("/api/v1/users").json()["total"] == 2
    for base in ("system_admin", "academic_admin"):
        response = academic.post(
            "/api/v1/users",
            json={"username": "elevated", "display_name": "越权", "role_id": accounts.roles[base]},
            headers=accounts.headers(academic),
        )
        assert response.status_code == 403
    assert (
        academic.post(
            "/api/v1/account-roles",
            json={"name": "同级", "base_role": "academic_admin", "permissions": []},
            headers=accounts.headers(academic),
        ).status_code
        == 403
    )
    assert (
        academic.patch(
            f"/api/v1/users/{accounts.admin_id}",
            json={"expected_revision": 1, "display_name": "越权"},
            headers=accounts.headers(academic),
        ).status_code
        == 403
    )
    grade = accounts.activate(result.json())
    assert grade.get("/api/v1/users").status_code == 403
    assert grade.get("/api/v1/account-audit").status_code == 403
    assert (
        grade.post(
            "/api/v1/account-roles",
            json={"name": "非法", "base_role": "teacher", "permissions": []},
            headers=accounts.headers(grade),
        ).status_code
        == 403
    )


def test_template_ceiling_dependencies_and_actor_ceiling(accounts: Accounts) -> None:
    for base, permissions, code in [
        ("teacher", ["schedule.publish"], "role.permissions_invalid"),
        ("grade_scheduler", ["*"], "role.permissions_invalid"),
        ("grade_scheduler", ["unknown"], "role.permissions_invalid"),
        ("grade_scheduler", ["schedule.run"], "role.dependencies_missing"),
        ("system_admin", [], "role.template_invalid"),
    ]:
        response = accounts.admin.post(
            "/api/v1/account-roles",
            json={"name": "非法", "base_role": base, "permissions": permissions},
            headers=accounts.headers(),
        )
        assert response.status_code == 422 and response.json()["code"] == code
    role = accounts.role(
        "账号专员", "academic_admin", ["account.manage", "role.manage", "account.audit.view"]
    )
    actor = accounts.activate(accounts.create("limited", role["id"]))
    assert (
        actor.post(
            "/api/v1/users",
            json={
                "username": "teacher",
                "display_name": "教师",
                "role_id": accounts.roles["teacher"],
            },
            headers=accounts.headers(actor),
        ).status_code
        == 403
    )
    lower = accounts.role("无业务权限", "teacher", [], actor)
    assert (
        actor.post(
            "/api/v1/users",
            json={"username": "empty", "display_name": "空权限", "role_id": lower["id"]},
            headers=accounts.headers(actor),
        ).status_code
        == 201
    )
    assert (
        actor.post(
            "/api/v1/account-roles",
            json={"name": "越权", "base_role": "teacher", "permissions": ["schedule.view.own"]},
            headers=accounts.headers(actor),
        ).status_code
        == 403
    )
    forbidden = accounts.role("超出自身", "teacher", ["schedule.view.own"])
    assert (
        actor.patch(
            f"/api/v1/account-roles/{forbidden['id']}",
            json={
                "name": "删去权限",
                "permissions": [],
                "expected_revision": forbidden["revision"],
            },
            headers=accounts.headers(actor),
        ).status_code
        == 403
    )
    assert not any(
        item["action"] == "role.create" and item["after"]["name"] == "超出自身"
        for item in actor.get("/api/v1/account-audit").json()["items"]
    )


def test_role_revision_builtin_and_in_use_protection(accounts: Accounts) -> None:
    role = accounts.role("只读教师", "teacher", ["schedule.view.own"])
    accounts.create("reader", role["id"])
    assert (
        accounts.admin.request(
            "DELETE",
            f"/api/v1/account-roles/{role['id']}",
            json={"expected_revision": 1},
            headers=accounts.headers(),
        ).status_code
        == 409
    )
    patch = {"name": "教师自定义", "permissions": ["schedule.view.own"], "expected_revision": 1}
    assert (
        accounts.admin.patch(
            f"/api/v1/account-roles/{role['id']}", json=patch, headers=accounts.headers()
        ).status_code
        == 200
    )
    assert (
        accounts.admin.patch(
            f"/api/v1/account-roles/{role['id']}", json=patch, headers=accounts.headers()
        ).status_code
        == 409
    )
    assert (
        accounts.admin.patch(
            f"/api/v1/account-roles/{role['id']}",
            json={**patch, "base_role": "academic_admin"},
            headers=accounts.headers(),
        ).status_code
        == 422
    )
    for role_id in accounts.roles.values():
        assert (
            accounts.admin.patch(
                f"/api/v1/account-roles/{role_id}", json=patch, headers=accounts.headers()
            ).status_code
            == 409
        )
        assert (
            accounts.admin.request(
                "DELETE",
                f"/api/v1/account-roles/{role_id}",
                json={"expected_revision": 1},
                headers=accounts.headers(),
            ).status_code
            == 409
        )
    unused = accounts.role("可删除", "teacher", [])
    assert (
        accounts.admin.request(
            "DELETE",
            f"/api/v1/account-roles/{unused['id']}",
            json={"expected_revision": 1},
            headers=accounts.headers(),
        ).status_code
        == 204
    )


def test_scope_validation_role_switch_and_cross_school(accounts: Accounts) -> None:
    response = accounts.admin.post(
        "/api/v1/users",
        json={
            "username": "grade",
            "display_name": "年级",
            "role_id": accounts.roles["grade_scheduler"],
        },
        headers=accounts.headers(),
    )
    assert response.status_code == 422
    credentials = accounts.create("scope", "grade_scheduler", grade_scope=["高一"])
    user = credentials["user"]
    first = accounts.activate(credentials)
    response = accounts.admin.patch(
        f"/api/v1/users/{user['id']}",
        json={"expected_revision": 2, "grade_scope": ["不存在"]},
        headers=accounts.headers(),
    )
    assert response.status_code == 422
    switched = accounts.admin.patch(
        f"/api/v1/users/{user['id']}",
        json={
            "expected_revision": 2,
            "role_id": accounts.roles["teacher"],
            "teacher_id": accounts.teacher_id,
        },
        headers=accounts.headers(),
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["grade_scope"] == []
    assert first.get("/api/v1/me").status_code == 401
    with SessionLocal() as db:
        school = School(name="其他学校")
        db.add(school)
        db.flush()
        other_roles = ensure_builtin_roles(db, school.id)
        other_teacher = Teacher(
            school_id=school.id,
            employee_no="other",
            name="别校教师",
            subject_code="CHN",
            grade_ids=["高一"],
        )
        db.add(other_teacher)
        db.flush()
        other_user = User(
            school_id=school.id,
            username="other",
            display_name="别校账号",
            role="teacher",
            role_id=other_roles["teacher"].id,
            password_hash=hash_password(PASSWORD),
        )
        db.add(other_user)
        db.commit()
        ids = other_roles["teacher"].id, other_teacher.id, other_user.id
    for fields in ({"role_id": ids[0]}, {"teacher_id": ids[1]}):
        denied = accounts.admin.patch(
            f"/api/v1/users/{user['id']}",
            json={"expected_revision": 3, **fields},
            headers=accounts.headers(),
        )
        assert denied.status_code == 404
    assert (
        accounts.admin.patch(
            f"/api/v1/users/{ids[2]}",
            json={"expected_revision": 1, "active": False},
            headers=accounts.headers(),
        ).status_code
        == 404
    )
    assert accounts.admin.get("/api/v1/users", params={"q": "other"}).json()["total"] == 0


def test_reset_and_status_revoke_all_sessions(accounts: Accounts) -> None:
    created = accounts.create("reset")
    first = accounts.activate(created)
    second = accounts.login("reset", PASSWORD)
    reset = accounts.admin.post(
        f"/api/v1/users/{created['user']['id']}/reset-password",
        json={"expected_revision": 2},
        headers=accounts.headers(),
    )
    assert reset.status_code == 200 and reset.headers["cache-control"] == "no-store"
    assert first.get("/api/v1/me").status_code == 401
    assert second.get("/api/v1/me").status_code == 401
    assert (
        first.post(
            "/api/v1/auth/login",
            json={"username": "reset", "password": PASSWORD, "school_id": accounts.school_id},
        ).status_code
        == 401
    )
    new = accounts.login("reset", reset.json()["temporary_password"])
    assert new.get("/api/v1/me").json()["must_change_password"]
    disabled = accounts.admin.patch(
        f"/api/v1/users/{created['user']['id']}",
        json={"expected_revision": 3, "active": False},
        headers=accounts.headers(),
    )
    assert disabled.status_code == 200
    assert new.get("/api/v1/me").status_code == 401
    assert (
        new.post(
            "/api/v1/auth/login",
            json={
                "username": "reset",
                "password": reset.json()["temporary_password"],
                "school_id": accounts.school_id,
            },
        ).status_code
        == 401
    )


def test_role_change_revokes_members_and_preserves_other_roles(accounts: Accounts) -> None:
    role = accounts.role("自定义教师", "teacher", ["schedule.view.own"])
    credentials = accounts.create("member", role["id"])
    member = accounts.activate(credentials)
    outsider = accounts.activate(accounts.create("outsider"))
    changed = accounts.admin.patch(
        f"/api/v1/account-roles/{role['id']}",
        json={
            "expected_revision": 1,
            "name": "空权限教师",
            "permissions": [],
        },
        headers=accounts.headers(),
    )
    assert changed.status_code == 200
    assert member.get("/api/v1/me").status_code == 401
    assert outsider.get("/api/v1/me").status_code == 200
    renewed = accounts.login("member", PASSWORD)
    assert renewed.get("/api/v1/me").json()["permissions"] == []
    assert (
        renewed.get("/api/v1/schedule-versions", params={"term_id": accounts.term_id}).status_code
        == 403
    )
    assert renewed.get("/api/v1/dashboard").status_code == 200
    listed = accounts.admin.get("/api/v1/users", params={"q": "member"}).json()["items"][0]
    assert listed["revision"] == 3


def test_readonly_custom_role_cannot_read_removed_capabilities_or_pii(accounts: Accounts) -> None:
    role = accounts.role("基础只读", "grade_scheduler", ["data.view"])
    client = accounts.activate(accounts.create("readonly", role["id"], grade_scope=["高一"]))
    assert client.get("/api/v1/teachers").status_code == 200
    assert "学生敏感样例" not in client.get("/api/v1/teachers").text
    paths = [
        "/api/v1/students",
        "/api/v1/rules?term_id=" + accounts.term_id,
        "/api/v1/ai/providers",
        "/api/v1/ai/provider-presets",
        "/api/v1/schedule-jobs?term_id=" + accounts.term_id,
        "/api/v1/schedule-versions?term_id=" + accounts.term_id,
        "/api/v1/schedule-versions/missing",
        "/api/v1/exports/missing",
        "/api/v1/users",
        "/api/v1/account-roles",
        "/api/v1/account-audit",
    ]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 403, (path, response.text)
        assert "学生敏感样例" not in response.text and "s-secret" not in response.text
    for path in ("/api/v1/dashboard", f"/api/v1/terms/{accounts.term_id}/readiness"):
        response = client.get(path)
        assert response.status_code == 200
        assert "学生敏感样例" not in response.text
    response = client.post(
        "/api/v1/prechecks", params={"term_id": accounts.term_id}, headers=accounts.headers(client)
    )
    assert response.status_code == 200 and response.json()["issues"] == []
    assert (
        client.post("/api/v1/teachers", json={}, headers=accounts.headers(client)).status_code
        == 403
    )


def test_scope_and_binding_changes_revoke_sessions(accounts: Accounts) -> None:
    created = accounts.create("scoped", "grade_scheduler", grade_scope=["高一"])
    client = accounts.activate(created)
    response = accounts.admin.patch(
        f"/api/v1/users/{created['user']['id']}",
        json={
            "expected_revision": 2,
            "grade_scope": ["高二"],
        },
        headers=accounts.headers(),
    )
    assert response.status_code == 200
    assert client.get("/api/v1/me").status_code == 401
    created = accounts.create("linked")
    client = accounts.activate(created)
    assert (
        client.get("/api/v1/schedule-versions", params={"term_id": accounts.term_id}).json() == []
    )
    response = accounts.admin.patch(
        f"/api/v1/users/{created['user']['id']}/teacher-link",
        json={
            "expected_revision": 2,
            "teacher_id": accounts.teacher_id,
        },
        headers=accounts.headers(),
    )
    assert response.status_code == 200
    assert client.get("/api/v1/me").status_code == 401


def test_search_pagination_conflicts_and_no_duplicate_credentials(accounts: Accounts) -> None:
    for index in range(3):
        accounts.create(f"search-{index}")
    response = accounts.admin.get("/api/v1/users", params={"q": "search-", "limit": 2})
    assert response.json()["total"] == 3 and len(response.json()["items"]) == 2
    more = accounts.admin.get("/api/v1/users", params={"q": "search-", "limit": 2, "offset": 2})
    assert len(more.json()["items"]) == 1
    assert accounts.admin.get("/api/v1/users", params={"q": "%"}).json()["total"] == 0
    duplicate = accounts.admin.post(
        "/api/v1/users",
        json={"username": "search-0", "display_name": "重复", "role_id": accounts.roles["teacher"]},
        headers=accounts.headers(),
    )
    assert duplicate.status_code == 409 and "temporary_password" not in duplicate.text
    role = accounts.role("重名角色", "teacher", [])
    assert (
        accounts.admin.post(
            "/api/v1/account-roles",
            json={"name": role["name"], "base_role": "teacher", "permissions": []},
            headers=accounts.headers(),
        ).status_code
        == 409
    )
    target = response.json()["items"][0]
    patch = {"expected_revision": 1, "display_name": "改名"}
    assert (
        accounts.admin.patch(
            f"/api/v1/users/{target['id']}", json=patch, headers=accounts.headers()
        ).status_code
        == 200
    )
    assert (
        accounts.admin.patch(
            f"/api/v1/users/{target['id']}", json=patch, headers=accounts.headers()
        ).status_code
        == 409
    )
    assert (
        accounts.admin.post(
            "/api/v1/users",
            json={"username": "space", "display_name": "  ", "role_id": accounts.roles["teacher"]},
            headers=accounts.headers(),
        ).status_code
        == 422
    )
    assert (
        accounts.admin.post(
            "/api/v1/users",
            json={
                "username": "extra",
                "display_name": "非法",
                "role_id": accounts.roles["teacher"],
                "school_id": "other",
            },
            headers=accounts.headers(),
        ).status_code
        == 422
    )


def test_self_and_last_admin_protection_with_concurrent_requests(accounts: Accounts) -> None:
    for fields in ({"active": False}, {"role_id": accounts.roles["teacher"]}):
        response = accounts.admin.patch(
            f"/api/v1/users/{accounts.admin_id}",
            json={"expected_revision": 1, **fields},
            headers=accounts.headers(),
        )
        assert response.status_code == 409
    second_credentials = accounts.create("second-admin", "system_admin")
    second = accounts.activate(second_credentials)
    assert (
        accounts.admin.patch(
            f"/api/v1/users/{accounts.admin_id}",
            json={"expected_revision": 1, "role_id": accounts.roles["teacher"]},
            headers=accounts.headers(),
        ).json()["code"]
        == "account.self_change"
    )

    def deactivate(source: TestClient, target: str, revision: int) -> int:
        return source.patch(
            f"/api/v1/users/{target}",
            json={"expected_revision": revision, "active": False},
            headers=accounts.headers(source),
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(deactivate, accounts.admin, second_credentials["user"]["id"], 2),
            pool.submit(deactivate, second, accounts.admin_id, 1),
        ]
        statuses = [future.result() for future in futures]
    assert statuses.count(200) == 1 and set(statuses) <= {200, 401, 409}
    with SessionLocal() as db:
        remaining = list(
            db.scalars(
                select(User).where(
                    User.school_id == accounts.school_id,
                    User.role == "system_admin",
                    User.active.is_(True),
                )
            )
        )
        assert len(remaining) == 1


def test_builtin_permissions_remain_compatible(accounts: Accounts) -> None:
    for base, expected in ROLE_PERMISSIONS.items():
        if base == "system_admin":
            me = accounts.admin.get("/api/v1/me").json()
        else:
            client = accounts.activate(
                accounts.create(
                    f"builtin-{base}",
                    base,
                    **({"grade_scope": ["高一"]} if base == "grade_scheduler" else {}),
                )
            )
            me = client.get("/api/v1/me").json()
        assert set(me["permissions"]) == expected


def test_batch_precheck_create_credentials_and_atomic_duplicate(accounts: Accounts) -> None:
    import base64
    from io import BytesIO

    from openpyxl import load_workbook

    rows = [
        {
            "username": "batch.one",
            "display_name": "一号教师",
            "role_name": "教师",
            "teacher_employee_no": "T-1",
        },
        {"username": "batch.two", "display_name": "二号教师", "role_name": "教师"},
    ]
    checked = accounts.admin.post(
        "/api/v1/users/batch/preview", json={"rows": rows}, headers=accounts.headers()
    )
    assert checked.status_code == 200 and checked.json()["valid"]
    payload = {"rows": [item["data"] for item in checked.json()["rows"]]}
    created = accounts.admin.post("/api/v1/users/batch", json=payload, headers=accounts.headers())
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    credentials = created.json()
    passwords = [item["temporary_password"] for item in credentials["items"]]
    assert len(set(passwords)) == 2
    workbook = load_workbook(BytesIO(base64.b64decode(credentials["file_base64"])))
    values = list(workbook.active.values)
    assert values[1][0:4] == ("batch.one", "一号教师", passwords[0], "教师")
    assert "report.export.own" in values[1][5]
    assert "跨年级教师" in values[1][7]
    workbook.close()
    assert accounts.activate(credentials["items"][0]).get("/api/v1/me").status_code == 200
    duplicate = accounts.admin.post("/api/v1/users/batch", json=payload, headers=accounts.headers())
    assert duplicate.status_code == 409 and "temporary_password" not in duplicate.text
    audit = accounts.admin.get("/api/v1/account-audit").text
    assert all(password not in audit for password in passwords)
    invalid = accounts.admin.post(
        "/api/v1/users/batch",
        json={"rows": [{**payload["rows"][1], "username": "never-created"}, payload["rows"][0]]},
        headers=accounts.headers(),
    )
    assert invalid.status_code == 409
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(User.id).where(
                    User.school_id == accounts.school_id, User.username == "never-created"
                )
            )
            is None
        )


def test_batch_file_errors_caps_dependencies_and_revision(accounts: Accounts) -> None:
    from backend.services.account_batch import HEADERS, workbook_bytes

    academic = accounts.activate(accounts.create("batch.academic", "academic_admin"))
    content = workbook_bytes(
        HEADERS,
        [
            ["bad.one", "一号", "系统管理员", "", "", "启用"],
            ["bad.two", "二号", "教师", "", "missing", "启用"],
            ["bad.three", "三号", "年级排课员", "", "", "启用"],
        ],
        "账号",
    )
    checked = academic.post(
        "/api/v1/users/batch/preview-file",
        files={"file": ("accounts.xlsx", content)},
        headers=accounts.headers(academic),
    )
    assert checked.status_code == 200 and not checked.json()["valid"]
    assert all(row["errors"] for row in checked.json()["rows"])
    malformed = accounts.admin.post(
        "/api/v1/users/batch/preview-file",
        files={"file": ("invalid.xlsx", b"bad zip")},
        headers=accounts.headers(),
    )
    assert malformed.status_code == 422
    role = accounts.role("批量教师模板", "teacher", ["schedule.view.own"])
    checked = accounts.admin.post(
        "/api/v1/users/batch/preview",
        json={"rows": [{"username": "stale.batch", "display_name": "老师", "role_id": role["id"]}]},
        headers=accounts.headers(),
    ).json()
    updated = accounts.admin.patch(
        f"/api/v1/account-roles/{role['id']}",
        json={"expected_revision": 1, "name": role["name"], "permissions": []},
        headers=accounts.headers(),
    )
    assert updated.status_code == 200
    response = accounts.admin.post(
        "/api/v1/users/batch",
        json={"rows": [checked["rows"][0]["data"]]},
        headers=accounts.headers(),
    )
    assert response.status_code == 409 and "temporary_password" not in response.text
    assert (
        accounts.admin.post(
            "/api/v1/users/batch/preview",
            json={"rows": [{"username": "same", "display_name": "人"}] * 201},
            headers=accounts.headers(),
        ).status_code
        == 422
    )
    assert accounts.admin.get("/api/v1/users/batch/template").status_code == 200


def test_batch_school_isolation_and_permission_removal(accounts: Accounts) -> None:
    with SessionLocal() as db:
        school = School(name="批次外校")
        db.add(school)
        db.flush()
        other_role = ensure_builtin_roles(db, school.id)["teacher"]
        teacher = Teacher(
            school_id=school.id, employee_no="OUT", name="外校老师", subject_code="CHN"
        )
        db.add(teacher)
        db.flush()
        role_id, teacher_id = other_role.id, teacher.id
        db.commit()
    rows = [
        {"username": "foreign.role", "display_name": "老师", "role_id": role_id},
        {
            "username": "foreign.teacher",
            "display_name": "老师",
            "role_name": "教师",
            "teacher_id": teacher_id,
        },
    ]
    checked = accounts.admin.post(
        "/api/v1/users/batch/preview", json={"rows": rows}, headers=accounts.headers()
    ).json()
    assert not checked["valid"] and all(row["errors"] for row in checked["rows"])
    member = accounts.activate(accounts.create("no.batch"))
    for path in ["/api/v1/users/batch/preview", "/api/v1/users/batch"]:
        assert (
            member.post(path, json={"rows": rows}, headers=accounts.headers(member)).status_code
            == 403
        )


def test_concurrent_batch_creates_exactly_once(accounts: Accounts) -> None:
    checked = accounts.admin.post(
        "/api/v1/users/batch/preview",
        json={"rows": [{"username": "batch.race", "display_name": "老师", "role_name": "教师"}]},
        headers=accounts.headers(),
    ).json()
    payload = {"rows": [checked["rows"][0]["data"]]}
    cookie = accounts.admin.cookies.get("scheduler_session")

    def submit() -> int:
        with TestClient(app) as caller:
            caller.cookies.set("scheduler_session", cookie)
            return caller.post(
                "/api/v1/users/batch", json=payload, headers=accounts.headers()
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(lambda _: submit(), range(2))) == [201, 409]
    with SessionLocal() as db:
        assert (
            len(
                list(
                    db.scalars(
                        select(User).where(
                            User.school_id == accounts.school_id, User.username == "batch.race"
                        )
                    )
                )
            )
            == 1
        )


def _published_teacher_fixture(accounts: Accounts) -> tuple[str, str, str]:
    from backend.infrastructure.models import (
        CourseRequirement,
        Period,
        ScheduleEntry,
        ScheduleVersion,
        Subject,
    )

    with SessionLocal() as db:
        teacher = Teacher(
            school_id=accounts.school_id, employee_no="T-2", name="其他教师", subject_code="MATH"
        )
        subject = Subject(school_id=accounts.school_id, code="MATH", name="数学")
        period = Period(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            sequence=1,
            name="第1节",
            starts_at="08:00",
            ends_at="08:45",
        )
        klass = db.scalar(select(AdminClass).where(AdminClass.school_id == accounts.school_id))
        published = ScheduleVersion(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            name="已发布总课表",
            state="published",
            created_by=accounts.admin_id,
        )
        draft = ScheduleVersion(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            name="私密草稿",
            state="draft",
            created_by=accounts.admin_id,
        )
        db.add_all([teacher, subject, period, published, draft])
        db.flush()
        requirement = CourseRequirement(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            subject_id=subject.id,
            target_type="admin_class",
            target_id=klass.id,
            teacher_id=accounts.teacher_id,
            weekly_lessons=2,
        )
        db.add(requirement)
        db.flush()
        for version in [published, draft]:
            for occurrence, teacher_id in enumerate([accounts.teacher_id, teacher.id]):
                db.add(
                    ScheduleEntry(
                        school_id=accounts.school_id,
                        version_id=version.id,
                        requirement_id=requirement.id,
                        occurrence=occurrence,
                        day=0,
                        period_id=period.id,
                        teacher_id=teacher_id,
                        target_type="admin_class",
                        target_id=klass.id,
                        notes={"student_name": "学生敏感样例"},
                    )
                )
        db.commit()
        return published.id, draft.id, teacher.id


def test_teacher_published_total_and_own_only_exports(accounts: Accounts) -> None:
    from io import BytesIO

    from openpyxl import load_workbook

    published, draft, other_teacher = _published_teacher_fixture(accounts)
    member = accounts.activate(accounts.create("published.teacher", teacher_id=accounts.teacher_id))
    overview = member.get("/api/v1/dashboard", params={"term_id": accounts.term_id})
    assert overview.status_code == 200, overview.text
    assert overview.json()["current_version"]["id"] == published
    versions = member.get("/api/v1/schedule-versions", params={"term_id": accounts.term_id}).json()
    assert [row["id"] for row in versions] == [published]
    response = member.get(f"/api/v1/schedule-versions/{published}")
    assert response.status_code == 200 and len(response.json()["entries"]) == 2
    assert len(response.json()["display_metadata"]["teachers"]) == 2
    assert "学生敏感样例" not in response.text
    assert member.get(f"/api/v1/schedule-versions/{draft}").status_code == 403
    headers = {**accounts.headers(member), "Idempotency-Key": "own-export"}
    created = member.post(
        "/api/v1/exports",
        json={
            "version_id": published,
            "format": "xlsx",
            "scope": {"type": "teacher", "teacher_ids": [accounts.teacher_id]},
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    export_id = created.json()["id"]
    downloaded = member.get(f"/api/v1/exports/{export_id}/download")
    assert downloaded.status_code == 200
    workbook = load_workbook(BytesIO(downloaded.content))
    rows = list(workbook.active.values)
    assert len(rows) == 2 and rows[1][4] == "跨年级教师"
    workbook.close()
    pdf = member.post(
        "/api/v1/exports",
        json={
            "version_id": published,
            "format": "pdf",
            "scope": {"type": "teacher", "teacher_ids": [accounts.teacher_id]},
        },
        headers={**accounts.headers(member), "Idempotency-Key": "own-pdf"},
    )
    assert member.get(f"/api/v1/exports/{pdf.json()['id']}/download").content.startswith(b"%PDF")
    for scope in [
        {"type": "all"},
        {"type": "teacher", "teacher_ids": [other_teacher]},
        {"type": "class", "target_ids": []},
    ]:
        assert (
            member.post(
                "/api/v1/exports",
                json={"version_id": published, "format": "xlsx", "scope": scope},
                headers={**accounts.headers(member), "Idempotency-Key": uuid4().hex},
            ).status_code
            == 403
        )
    another = accounts.activate(accounts.create("other.teacher", teacher_id=accounts.teacher_id))
    assert another.get(f"/api/v1/exports/{export_id}/download").status_code == 403
    admin_export = accounts.admin.post(
        "/api/v1/exports",
        json={"version_id": published, "format": "xlsx", "scope": {"type": "all"}},
        headers={**accounts.headers(), "Idempotency-Key": uuid4().hex},
    )
    assert member.get(f"/api/v1/exports/{admin_export.json()['id']}/download").status_code == 403
    unbound = accounts.activate(accounts.create("unbound.total"))
    assert unbound.get(f"/api/v1/schedule-versions/{published}").status_code == 200
    assert (
        unbound.post(
            "/api/v1/exports",
            json={
                "version_id": published,
                "format": "xlsx",
                "scope": {"type": "teacher", "teacher_ids": []},
            },
            headers={**accounts.headers(unbound), "Idempotency-Key": uuid4().hex},
        ).status_code
        == 409
    )
    with SessionLocal() as db:
        user = db.get(User, member.get("/api/v1/me").json()["id"])
        user.teacher_id = other_teacher
        db.commit()
    assert member.get(f"/api/v1/exports/{export_id}/download").status_code == 403
    assert (
        member.post(
            "/api/v1/exports",
            json={
                "version_id": published,
                "format": "xlsx",
                "scope": {"type": "teacher", "teacher_ids": [accounts.teacher_id]},
            },
            headers=headers,
        ).status_code
        == 403
    )


def test_grade_scope_reduction_blocks_old_export_reads_retries_and_replays(
    accounts: Accounts,
) -> None:
    published, _, _ = _published_teacher_fixture(accounts)
    credentials = accounts.create("grade.export", "grade_scheduler", grade_scope=["高一", "高二"])
    member = accounts.activate(credentials)
    body = {"version_id": published, "format": "xlsx", "scope": {"type": "all"}}
    created = member.post(
        "/api/v1/exports",
        json=body,
        headers={**accounts.headers(member), "Idempotency-Key": "old-grade-export"},
    )
    assert created.status_code == 200, created.text
    export_id = created.json()["id"]
    assert member.get(f"/api/v1/exports/{export_id}/download").status_code == 200
    reduced = accounts.admin.patch(
        f"/api/v1/users/{credentials['user']['id']}",
        json={"expected_revision": credentials["user"]["revision"] + 1, "grade_scope": ["高一"]},
        headers=accounts.headers(),
    )
    assert reduced.status_code == 200, reduced.text
    member = accounts.login("grade.export", PASSWORD)
    for path in (f"/api/v1/exports/{export_id}", f"/api/v1/exports/{export_id}/download"):
        assert member.get(path).status_code == 403
    assert (
        member.post(
            f"/api/v1/exports/{export_id}/retry",
            json={"expected_revision": 1},
            headers={**accounts.headers(member), "Idempotency-Key": uuid4().hex},
        ).status_code
        == 403
    )
    assert (
        member.post(
            "/api/v1/exports",
            json=body,
            headers={**accounts.headers(member), "Idempotency-Key": "old-grade-export"},
        ).status_code
        == 403
    )
    fresh = member.post(
        "/api/v1/exports",
        json=body,
        headers={**accounts.headers(member), "Idempotency-Key": uuid4().hex},
    )
    assert fresh.status_code == 200 and fresh.json()["scope"]["grades"] == ["高一"]


def test_ai_confirm_requires_current_ai_permission_before_idempotent_replay(
    accounts: Accounts,
) -> None:
    from backend.api.schemas import AIIntakeConfirmRequest
    from backend.infrastructure.models import AIConversionJob, AIProviderProfile, IdempotencyRecord
    from backend.services.ai_access import ai_access_snapshot
    from backend.services.idempotency import request_hash

    member = accounts.activate(
        accounts.create("grade.revoked.ai", "grade_scheduler", grade_scope=["高一"])
    )
    me = member.get("/api/v1/me").json()
    key = uuid4().hex
    payload = {"expected_revision": 1}
    with SessionLocal() as db:
        actor = db.get(User, me["id"])
        profile = AIProviderProfile(
            school_id=accounts.school_id,
            owner_user_id=actor.id,
            name="revocation test",
            kind="custom",
            protocol="openai_chat",
            base_url="https://example.test",
            models_url="https://example.test/models",
            model="unused",
            encrypted_api_key="unused",
            created_by=actor.id,
            updated_by=actor.id,
        )
        db.add(profile)
        db.flush()
        job = AIConversionJob(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            provider_profile_id=profile.id,
            created_by=actor.id,
            idempotency_key=uuid4().hex,
            mode="intake_session",
            status="completed",
            provider_snapshot={"access_scope": ai_access_snapshot(actor)},
        )
        db.add(job)
        db.flush()
        job_id = job.id
        db.add(
            IdempotencyRecord(
                school_id=accounts.school_id,
                actor_id=actor.id,
                operation="ai.intake.confirm",
                idempotency_key=key,
                request_hash=request_hash(
                    {"session_id": job_id, **AIIntakeConfirmRequest(**payload).model_dump()}
                ),
                resource_type="schedule_job",
                resource_id=job.id,
                status="completed",
            )
        )
        db.commit()
    path = f"/api/v1/ai/intake-sessions/{job_id}"
    assert (
        member.post(
            path + "/confirm",
            json=payload,
            headers={**accounts.headers(member), "Idempotency-Key": key},
        ).status_code
        == 200
    )
    role = accounts.role(
        "ordinary scheduling only",
        "grade_scheduler",
        [p for p in me["permissions"] if p not in {"ai.convert", "ai.provider.personal.manage"}],
    )
    current = accounts.admin.get("/api/v1/users?q=grade.revoked.ai").json()["items"][0]
    updated = accounts.admin.patch(
        f"/api/v1/users/{me['id']}",
        json={"expected_revision": current["revision"], "role_id": role["id"]},
        headers=accounts.headers(),
    )
    assert updated.status_code == 200, updated.text
    assert member.get("/api/v1/me").status_code == 401
    member = accounts.login(me["username"], PASSWORD)
    assert "schedule.run" in member.get("/api/v1/me").json()["permissions"]
    assert member.get(path).status_code == 403
    # Both a fresh confirmation and a historical successful key must recheck
    # AI access even though the account can still run ordinary scheduling.
    for request_key in (uuid4().hex, key):
        denied = member.post(
            path + "/confirm",
            json=payload,
            headers={**accounts.headers(member), "Idempotency-Key": request_key},
        )
        assert denied.status_code == 403, denied.text


def test_ai_context_and_history_follow_current_grade_authority(accounts: Accounts) -> None:
    from backend.infrastructure.models import (
        AIConversionJob,
        AIProviderProfile,
        CourseRequirement,
        Subject,
    )
    from backend.services.ai_access import ai_access_snapshot, ai_job_actor
    from backend.services.ai_session import context_snapshot
    from backend.shared.errors import DomainError

    member = accounts.activate(accounts.create("grade.ai", "grade_scheduler", grade_scope=["高一"]))
    user_id = member.get("/api/v1/me").json()["id"]
    with SessionLocal() as db:
        actor = db.get(User, user_id)
        profile = AIProviderProfile(
            school_id=accounts.school_id,
            owner_user_id=user_id,
            name="scope test",
            kind="custom",
            protocol="openai_chat",
            base_url="https://example.test",
            models_url="https://example.test/models",
            model="scope-test",
            encrypted_api_key="unused",
            created_by=user_id,
            updated_by=user_id,
        )
        hidden = AdminClass(
            school_id=accounts.school_id, term_id=accounts.term_id, name="高二秘密班", grade="高二"
        )
        subject = Subject(school_id=accounts.school_id, code="TEST", name="测试科目")
        db.add_all([profile, hidden, subject])
        db.flush()
        db.add(
            CourseRequirement(
                school_id=accounts.school_id,
                term_id=accounts.term_id,
                subject_id=subject.id,
                target_type="admin_class",
                target_id=hidden.id,
                teacher_id=accounts.teacher_id,
                weekly_lessons=1,
            )
        )
        job = AIConversionJob(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            provider_profile_id=profile.id,
            created_by=user_id,
            idempotency_key=uuid4().hex,
            mode="intake_session",
            provider_snapshot={"access_scope": ai_access_snapshot(actor)},
            status="completed",
        )
        db.add(job)
        db.commit()
        snapshot = context_snapshot(db, job)
        assert {row["grade"] for row in snapshot["classes"]} == {"高一"}
        assert snapshot["course_requirements"] == []
        job_id = job.id
    assert member.get(f"/api/v1/ai/intake-sessions/{job_id}").status_code == 200
    with SessionLocal() as db:
        actor = db.get(User, user_id)
        actor.grade_scope = ["高二"]
        db.commit()
    assert member.get(f"/api/v1/ai/intake-sessions/{job_id}").status_code == 403
    assert member.get(f"/api/v1/ai/conversions/{job_id}").status_code == 403
    with SessionLocal() as db:
        job = db.get(AIConversionJob, job_id)
        with pytest.raises(DomainError, match="历史 AI 会话"):
            ai_job_actor(db, job)
        actor = db.get(User, user_id)
        actor.grade_scope = ["高一"]
        actor.active = False
        db.commit()
        with pytest.raises(DomainError, match="账号已不可用"):
            ai_job_actor(db, job)


def test_exports_sort_by_time_and_remove_other_grade_activity_targets(accounts: Accounts) -> None:
    from backend.infrastructure.models import (
        ExportJob,
        Period,
        ScheduleEntry,
        SchedulePlan,
        ScheduleSnapshot,
        ScheduleVersion,
    )
    from backend.services.reporting import _rows

    published, _, _ = _published_teacher_fixture(accounts)
    with SessionLocal() as db:
        entries = list(
            db.scalars(select(ScheduleEntry).where(ScheduleEntry.version_id == published))
        )
        early = db.get(Period, entries[0].period_id)
        early.name, early.starts_at = "早自习", "07:10"
        late = Period(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            sequence=2,
            name="上午第1节",
            starts_at="08:00",
            ends_at="08:45",
        )
        hidden = AdminClass(
            school_id=accounts.school_id, term_id=accounts.term_id, name="高二秘密班", grade="高二"
        )
        db.add_all([late, hidden])
        db.flush()
        entries[1].period_id = late.id
        plan = SchedulePlan(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            name="导出范围测试",
            created_by=accounts.admin_id,
        )
        db.add(plan)
        db.flush()
        snapshot = ScheduleSnapshot(
            school_id=accounts.school_id,
            term_id=accounts.term_id,
            plan_id=plan.id,
            data_version=1,
            rule_version=1,
            input_hash="test-export-scope",
            payload={
                "slots": [{"key": "0:2", "id": late.id}],
                "activities": [
                    {
                        "id": "mixed",
                        "name": "固定活动",
                        "display_mode": "visible",
                        "scope": {"type": "class", "target_ids": [entries[0].target_id, hidden.id]},
                        "slots": ["0:2"],
                    }
                ],
            },
        )
        db.add(snapshot)
        db.flush()
        db.get(ScheduleVersion, published).snapshot_id = snapshot.id
        db.flush()
        _, rows = _rows(
            db,
            ExportJob(
                school_id=accounts.school_id,
                version_id=published,
                format="xlsx",
                created_by=accounts.admin_id,
                scope={"type": "grade", "grades": ["高一"]},
            ),
        )
        assert rows[0][1] == "早自习"
        assert "高二秘密班" not in str(rows) and hidden.id not in str(rows)
