from __future__ import annotations

from itertools import combinations
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import ExportJob
from backend.services.reporting import generate_published_exports
from tests.conftest import write_headers


def test_complete_schedule_publish_and_export_flow(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    terms_response = client.get("/api/v1/terms")
    assert terms_response.status_code == 200
    term = terms_response.json()[0]

    readiness = client.get(f"/api/v1/terms/{term['id']}/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["can_schedule"] is True

    plan_response = client.post(
        "/api/v1/schedule-plans",
        json={
            "term_id": term["id"],
            "name": "自动化验收方案",
            "scope": {"type": "grade", "grades": ["高一"]},
            "profile": "balanced",
        },
        headers=write_headers(csrf),
    )
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()

    schedule_key = f"schedule-{uuid4()}"
    job_response = client.post(
        f"/api/v1/schedule-jobs?plan_id={plan['id']}",
        headers=write_headers(csrf, idempotency_key=schedule_key),
    )
    assert job_response.status_code == 200, job_response.text
    job = client.get(f"/api/v1/schedule-jobs/{job_response.json()['id']}").json()
    assert job["status"] == "completed"
    assert job["feasible"] is True
    assert job["result_version_id"]
    duplicate_job = client.post(
        f"/api/v1/schedule-jobs?plan_id={plan['id']}",
        headers=write_headers(csrf, idempotency_key=schedule_key),
    )
    assert duplicate_job.status_code == 200
    assert duplicate_job.json()["id"] == job["id"]
    reused_key = client.post(
        "/api/v1/schedule-jobs?plan_id=different-request",
        headers=write_headers(csrf, idempotency_key=schedule_key),
    )
    assert reused_key.status_code == 409
    assert reused_key.json()["code"] == "idempotency.key_reused"

    version_response = client.get(
        f"/api/v1/schedule-versions/{job['result_version_id']}"
    )
    assert version_response.status_code == 200
    version = version_response.json()
    assert version["state"] == "draft"
    assert len(version["entries"]) == 18

    first_entry = version["entries"][0]
    lock_response = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        json={
            "command_type": "LockSession",
            "expected_revision": version["revision"],
            "payload": {"entry_id": first_entry["id"]},
            "idempotency_key": f"lock-{uuid4()}",
        },
        headers=write_headers(csrf),
    )
    assert lock_response.status_code == 200, lock_response.text
    locked = lock_response.json()
    assert next(
        entry for entry in locked["entries"] if entry["id"] == first_entry["id"]
    )["locked"] is True

    undo_response = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        json={
            "command_type": "Undo",
            "expected_revision": locked["revision"],
            "payload": {"command_id": locked["command_id"]},
            "idempotency_key": f"undo-{uuid4()}",
        },
        headers=write_headers(csrf),
    )
    assert undo_response.status_code == 200, undo_response.text
    edited = undo_response.json()

    swap_response = None
    original_positions: dict[str, tuple[int, str]] = {}
    for left, right in combinations(edited["entries"], 2):
        if (left["day"], left["period_id"]) == (right["day"], right["period_id"]):
            continue
        candidate = client.post(
            f"/api/v1/schedule-versions/{version['id']}/commands",
            json={
                "command_type": "SwapSessions",
                "expected_revision": edited["revision"],
                "payload": {
                    "entry_id": left["id"],
                    "swap_entry_id": right["id"],
                },
                "idempotency_key": f"swap-{uuid4()}",
            },
            headers=write_headers(csrf),
        )
        if candidate.status_code == 200:
            swap_response = candidate
            original_positions = {
                left["id"]: (left["day"], left["period_id"]),
                right["id"]: (right["day"], right["period_id"]),
            }
            break
    assert swap_response is not None, "演示课表中应至少存在一组可安全交换课程"
    swapped = swap_response.json()
    swapped_entries = {item["id"]: item for item in swapped["entries"]}
    left_id, right_id = original_positions
    assert (
        swapped_entries[left_id]["day"],
        swapped_entries[left_id]["period_id"],
    ) == original_positions[right_id]
    assert (
        swapped_entries[right_id]["day"],
        swapped_entries[right_id]["period_id"],
    ) == original_positions[left_id]

    swap_undo = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        json={
            "command_type": "Undo",
            "expected_revision": swapped["revision"],
            "payload": {"command_id": swapped["command_id"]},
            "idempotency_key": f"undo-swap-{uuid4()}",
        },
        headers=write_headers(csrf),
    )
    assert swap_undo.status_code == 200, swap_undo.text
    edited = swap_undo.json()
    restored_entries = {item["id"]: item for item in edited["entries"]}
    for entry_id, position in original_positions.items():
        assert (
            restored_entries[entry_id]["day"],
            restored_entries[entry_id]["period_id"],
        ) == position
    repeated_undo = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        json={
            "command_type": "Undo",
            "expected_revision": edited["revision"],
            "payload": {"command_id": swapped["command_id"]},
            "idempotency_key": f"repeat-undo-{uuid4()}",
        },
        headers=write_headers(csrf),
    )
    assert repeated_undo.status_code == 409
    assert repeated_undo.json()["code"] == "schedule.command_already_reverted"

    validation = client.post(
        f"/api/v1/schedule-versions/{version['id']}/validate",
        headers=write_headers(csrf),
    )
    assert validation.status_code == 200
    assert validation.json()["valid"] is True

    publish_key = f"publish-{uuid4()}"
    publish_payload = {
        "name": "2026 秋季正式课表",
        "effective_from": "2026-09-01",
        "effective_to": "2027-01-31",
        "expected_revision": edited["revision"],
        "notes": "自动化闭环验收",
    }
    publish_response = client.post(
        f"/api/v1/schedule-versions/{version['id']}/publish",
        json=publish_payload,
        headers=write_headers(csrf, idempotency_key=publish_key),
    )
    assert publish_response.status_code == 200, publish_response.text
    assert publish_response.json()["state"] == "published"
    duplicate_publish = client.post(
        f"/api/v1/schedule-versions/{version['id']}/publish",
        json=publish_payload,
        headers=write_headers(csrf, idempotency_key=publish_key),
    )
    assert duplicate_publish.status_code == 200
    assert duplicate_publish.json()["id"] == version["id"]

    school_id = client.get("/api/v1/me").json()["school_id"]
    generate_published_exports(version["id"], school_id)
    with SessionLocal() as db:
        automatic_exports = list(
            db.scalars(
                select(ExportJob).where(
                    ExportJob.version_id == version["id"],
                )
            )
        )
    assert {item.format for item in automatic_exports} == {"xlsx", "pdf"}
    assert all(item.status == "completed" for item in automatic_exports)

    export_response = client.post(
        "/api/v1/exports",
        json={"version_id": version["id"], "format": "xlsx", "scope": {"type": "all"}},
        headers=write_headers(csrf, idempotency_key=f"export-{uuid4()}"),
    )
    assert export_response.status_code == 200, export_response.text
    export_id = export_response.json()["id"]
    export = client.get(f"/api/v1/exports/{export_id}")
    assert export.status_code == 200
    assert export.json()["status"] == "completed"

    download = client.get(f"/api/v1/exports/{export_id}/download")
    assert download.status_code == 200
    assert download.content.startswith(b"PK")
