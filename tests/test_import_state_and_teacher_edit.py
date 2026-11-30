"""Regression checks for committed import immutability and editable teacher limits."""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from tests.conftest import write_headers


def _upload_teacher(client: TestClient, csrf: str, term_id: str) -> dict:
    employee_no = f"STATE-{uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/imports",
        headers=write_headers(csrf),
        data={"term_id": term_id, "import_type": "teachers"},
        files={
            "file": (
                "teacher.csv",
                f"teacher_id,teacher_name,subject,weekly_capacity\n{employee_no},测试教师,语文,12\n".encode(),
                "text/csv",
            )
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_committed_import_cannot_be_revalidated_or_remapped(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    term_id = client.get("/api/v1/terms").json()[0]["id"]
    batch = _upload_teacher(client, csrf, term_id)
    assert batch["status"] == "validated"
    batch_id = batch["batch_id"]
    committed = client.post(
        f"/api/v1/imports/{batch_id}/commit",
        headers=write_headers(csrf, idempotency_key=uuid4().hex),
    )
    assert committed.status_code == 200, committed.text

    revalidate = client.post(
        f"/api/v1/imports/{batch_id}/validate", headers=write_headers(csrf)
    )
    remap = client.post(
        f"/api/v1/imports/{batch_id}/mapping",
        headers=write_headers(csrf),
        json={"mapping": batch["mapping"]},
    )
    assert revalidate.status_code == remap.status_code == 409
    assert client.get(f"/api/v1/imports/{batch_id}/issues").json()["status"] == "committed"


def test_import_mapping_rejects_unknown_and_duplicate_fields(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    term_id = client.get("/api/v1/terms").json()[0]["id"]
    batch = _upload_teacher(client, csrf, term_id)
    endpoint = f"/api/v1/imports/{batch['batch_id']}/mapping"
    for mapping in (
        {"missing_column": "employee_no"},
        {"teacher_id": "missing_field"},
        {"teacher_id": "name", "teacher_name": "name"},
    ):
        response = client.post(endpoint, headers=write_headers(csrf), json={"mapping": mapping})
        assert response.status_code == 422, response.text


def test_pending_import_requires_explicit_confirmation(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    term_id = client.get("/api/v1/terms").json()[0]["id"]
    employee_no = f"PENDING-{uuid4().hex[:8]}"
    uploaded = client.post(
        "/api/v1/imports",
        headers=write_headers(csrf),
        data={"term_id": term_id, "import_type": "teachers"},
        files={
            "file": (
                "pending.csv",
                f"teacher_id,teacher_name,subject\n{employee_no},待确认教师,语文\n".encode(),
                "text/csv",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    batch = uploaded.json()
    assert batch["status"] == "validated"
    assert batch["summary"]["pending"] > 0
    endpoint = f"/api/v1/imports/{batch['batch_id']}/commit"
    key = uuid4().hex
    blocked = client.post(endpoint, headers=write_headers(csrf, idempotency_key=key))
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "import.pending_confirmation_required"
    confirmed = client.post(
        endpoint,
        headers={**write_headers(csrf, idempotency_key=key), "X-Confirm-Pending": "true"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "committed"


def test_teacher_constraints_can_be_read_and_edited(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    employee_no = f"EDIT-{uuid4().hex[:8]}"
    created = client.post(
        "/api/v1/teachers",
        headers=write_headers(csrf),
        json={
            "employee_no": employee_no,
            "name": "编辑测试",
            "subject_code": "CHN",
            "weekly_capacity": 16,
            "preferred_slots": ["0:2"],
            "max_daily_periods": 5,
            "max_consecutive_periods": 3,
            "allow_double_period": False,
        },
    )
    assert created.status_code == 200, created.text
    teacher = created.json()
    assert teacher["preferred_slots"] == ["0:2"]
    assert teacher["max_daily_periods"] == 5
    assert teacher["allow_double_period"] is False

    invalid = client.patch(
        f"/api/v1/teachers/{teacher['id']}",
        headers=write_headers(csrf),
        json={"expected_revision": teacher["revision"], "changes": {"max_daily_periods": -1}},
    )
    assert invalid.status_code == 422
    updated = client.patch(
        f"/api/v1/teachers/{teacher['id']}",
        headers=write_headers(csrf),
        json={
            "expected_revision": teacher["revision"],
            "changes": {"max_daily_periods": 4, "declared_weekly_periods": 15},
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["max_daily_periods"] == 4
    assert updated.json()["declared_weekly_periods"] == 15
