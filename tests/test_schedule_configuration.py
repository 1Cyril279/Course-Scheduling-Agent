from __future__ import annotations

from copy import deepcopy
from uuid import uuid4

from fastapi.testclient import TestClient

from tests.conftest import write_headers


def _active_term(client: TestClient) -> dict[str, object]:
    return next(item for item in client.get("/api/v1/terms").json() if item["active"])


def test_schedule_config_draft_validation_publish_and_revision(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    term = _active_term(client)
    configs = client.get(f"/api/v1/terms/{term['id']}/schedule-configs").json()
    published = next(item for item in configs if item["state"] == "published")

    created_response = client.post(
        f"/api/v1/terms/{term['id']}/schedule-configs",
        json={"name": f"测试自定义作息-{uuid4()}"},
        headers=write_headers(csrf),
    )
    assert created_response.status_code == 200, created_response.text
    draft = created_response.json()
    assert draft["state"] == "draft"
    assert draft["version"] > published["version"]

    overlapping = deepcopy(draft["definition"])
    profile = overlapping["profiles"][0]
    profile["blocks"][1]["starts_at"] = profile["blocks"][0]["starts_at"]
    invalid_response = client.patch(
        f"/api/v1/schedule-configs/{draft['id']}",
        json={
            "expected_revision": draft["revision"],
            "definition": overlapping,
        },
        headers=write_headers(csrf),
    )
    assert invalid_response.status_code == 400
    assert invalid_response.json()["code"] == "schedule_config.overlap"

    customized = deepcopy(draft["definition"])
    customized["assignments"][5]["enabled"] = True
    saved_response = client.patch(
        f"/api/v1/schedule-configs/{draft['id']}",
        json={
            "expected_revision": draft["revision"],
            "name": "周中周末自定义作息",
            "definition": customized,
        },
        headers=write_headers(csrf),
    )
    assert saved_response.status_code == 200, saved_response.text
    saved = saved_response.json()

    stale_response = client.patch(
        f"/api/v1/schedule-configs/{draft['id']}",
        json={"expected_revision": draft["revision"], "name": "过期修改"},
        headers=write_headers(csrf),
    )
    assert stale_response.status_code == 409
    assert stale_response.json()["code"] == "schedule_config.revision_conflict"

    publish_response = client.post(
        f"/api/v1/schedule-configs/{draft['id']}/publish",
        json={"expected_revision": saved["revision"]},
        headers=write_headers(csrf),
    )
    assert publish_response.status_code == 200, publish_response.text
    assert publish_response.json()["state"] == "published"
    periods = client.get(f"/api/v1/schedule-configs/{draft['id']}/periods").json()
    assert {item["profile_key"] for item in periods} == {"weekday", "weekend"}
    assert max(
        item["sequence"] for item in periods if item["profile_key"] == "weekend"
    ) == 10
    refreshed_term = next(
        item for item in client.get("/api/v1/terms").json() if item["id"] == term["id"]
    )
    assert refreshed_term["teaching_days"] == [0, 1, 2, 3, 4, 5]


def test_priority_scheme_and_consecutive_load_contract(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    scheme = client.get("/api/v1/course-priority-scheme").json()
    renamed = deepcopy(scheme["tiers"])
    renamed[0]["name"] = "核心理科"
    updated = client.put(
        "/api/v1/course-priority-scheme",
        json={"expected_revision": scheme["revision"], "tiers": renamed},
        headers=write_headers(csrf),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["tiers"][0]["name"] == "核心理科"

    term = _active_term(client)
    requirements = client.get(
        f"/api/v1/course-requirements?term_id={term['id']}"
    ).json()
    requirement = next(item for item in requirements if item["weekly_lessons"] >= 2)
    weekly = requirement["weekly_lessons"]
    valid_parameters = {
        "block_length": 2,
        "block_occurrences_per_week": 1,
        "single_occurrences_per_week": weekly - 2,
    }
    valid = client.post(
        "/api/v1/rules",
        json={
            "term_id": term["id"],
            "rule_type": "consecutive",
            "schema_version": 2,
            "scope": {
                "type": "requirement",
                "requirement_ids": [requirement["id"]],
            },
            "hardness": "hard",
            "weight_level": 5,
            "parameters": valid_parameters,
            "enabled": True,
        },
        headers=write_headers(csrf),
    )
    assert valid.status_code == 200, valid.text

    invalid = client.post(
        "/api/v1/rules",
        json={
            "term_id": term["id"],
            "rule_type": "consecutive",
            "schema_version": 2,
            "scope": {
                "type": "requirement",
                "requirement_ids": [requirement["id"]],
            },
            "hardness": "hard",
            "weight_level": 5,
            "parameters": {
                **valid_parameters,
                "single_occurrences_per_week": weekly,
            },
            "enabled": True,
        },
        headers=write_headers(csrf),
    )
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "rule.consecutive_load_mismatch"

    plan = client.post(
        "/api/v1/schedule-plans",
        json={
            "term_id": term["id"],
            "name": "连堂组成回归测试",
            "scope": {"type": "grade", "grades": ["高一"]},
            "profile": "balanced",
        },
        headers=write_headers(csrf),
    )
    assert plan.status_code == 200, plan.text
    job = client.post(
        f"/api/v1/schedule-jobs?plan_id={plan.json()['id']}",
        headers=write_headers(csrf, idempotency_key=f"consecutive-{uuid4()}"),
    )
    assert job.status_code == 200, job.text
    completed = client.get(f"/api/v1/schedule-jobs/{job.json()['id']}").json()
    assert completed["status"] == "completed"
    assert completed["feasible"] is True
    version = client.get(
        f"/api/v1/schedule-versions/{completed['result_version_id']}"
    ).json()
    selected_entries = [
        item for item in version["entries"] if item["requirement_id"] == requirement["id"]
    ]
    assert sum(item["duration"] for item in selected_entries) == weekly
    assert [item["duration"] for item in selected_entries].count(2) == 1
