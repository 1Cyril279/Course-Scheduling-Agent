from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import ScheduleJob, ScheduleVersion
from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
from backend.modules.ai_intake.domain import ModelUsage, StructuredModelResult
from backend.modules.ai_intake.semantic import empty_semantic_draft
from tests.conftest import write_headers


@pytest.fixture
def clear_published_ranges(authenticated_client):
    # Other API tests use this seeded term. Isolate their published date ranges.
    client, _ = authenticated_client
    school_id = client.get("/api/v1/me").json()["school_id"]
    with SessionLocal() as db:
        versions = list(
            db.scalars(
                select(ScheduleVersion).where(
                    ScheduleVersion.school_id == school_id, ScheduleVersion.state == "published"
                )
            )
        )
        ids = [v.id for v in versions]
        for version in versions:
            version.state = "archived"
        db.commit()
    try:
        yield
    finally:
        with SessionLocal() as db:
            for version_id in ids:
                db.get(ScheduleVersion, version_id).state = "published"
            db.commit()


def test_intake_questions_confirmation_and_publish_are_separate(
    authenticated_client, monkeypatch, clear_published_ranges
):
    client, csrf = authenticated_client
    term = client.get("/api/v1/terms").json()[0]
    first = empty_semantic_draft()
    first["class_groups"] = [
        {"grade": "高一", "class_names": ["高一1班"], "class_type": "普通班", "selections": []}
    ]
    first["course_patterns"] = [
        {
            "grade": "高一",
            "class_names": ["高一1班"],
            "subject_name": "数学",
            "teacher_name": "张伟",
            "room_name": "高一1班",
            "weekly_lessons": 5,
            "duration": 1,
        }
    ]
    second = empty_semantic_draft()
    second["reviewed_categories"] = [
        "teacher_limits",
        "room_policy",
        "preferences",
        "walking",
        "scope",
    ]
    second["schedule_scope"] = {
        "type": "all",
        "grades": [],
        "class_names": [],
        "effective_from": None,
        "effective_to": None,
        "all_term": True,
    }
    second["additional_restrictions_confirmed"] = True
    responses = [first, second]
    with SessionLocal() as db:
        jobs_before = db.scalar(select(func.count()).select_from(ScheduleJob))

    def replay(self, config, **kwargs):
        return StructuredModelResult(payload=responses.pop(0), usage=ModelUsage())

    monkeypatch.setattr(OpenAICompatibleAdapter, "structure", replay)
    provider = client.post(
        "/api/v1/ai/providers",
        json={
            "kind": "custom",
            "name": "回放验收",
            "base_url": "https://model.example/v1",
            "models_url": "https://model.example/v1/models",
            "model": "replay",
            "api_key": "test-only",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert provider.status_code == 200, provider.text
    result = client.post(
        "/api/v1/ai/intake-sessions",
        data={
            "term_id": term["id"],
            "provider_profile_id": provider.json()["id"],
            "text_input": "排高一1班数学，其他规则请逐项问我。",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert result.status_code == 200, result.text
    url = "/api/v1/ai/intake-sessions/" + result.json()["id"]
    session = client.get(url).json()
    assert session["status"] == "awaiting_answer", session
    assert 1 <= len(session["questions"]) <= 3
    premature = client.post(
        url + "/confirm",
        json={"expected_revision": session["revision"]},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert premature.status_code == 409
    answer = client.post(
        url + "/messages",
        json={
            "expected_revision": session["revision"],
            "content": "本学期全部；无额外限制。教师和教室沿用已有资料，无特殊偏好，不新增走班。",
            "question_ids": [q["id"] for q in session["questions"]],
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert answer.status_code == 200, answer.text
    session = client.get(url).json()
    assert session["status"] == "ready_for_confirmation", session
    assert not session["schedule_job_id"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ScheduleJob)) == jobs_before
    key = str(uuid4())
    payload = {"expected_revision": session["revision"]}
    confirmed = client.post(
        url + "/confirm", json=payload, headers=write_headers(csrf, idempotency_key=key)
    )
    assert confirmed.status_code == 200, confirmed.text
    session = client.get(url).json()
    assert session["status"] == "completed", session
    version = client.get("/api/v1/schedule-versions/" + session["result_version_id"]).json()
    assert version["state"] == "draft"
    again = client.post(
        url + "/confirm", json=payload, headers=write_headers(csrf, idempotency_key=key)
    )
    assert again.status_code == 200
    assert again.json()["schedule_job_id"] == session["schedule_job_id"]
    responses.append(
        {"action": "publish", "effective_from": "2026-09-01", "effective_to": "2026-12-31"}
    )
    preview = client.post(
        url + "/messages",
        json={
            "expected_revision": session["revision"],
            "content": "发布本学期课表，9月1日至12月31日。",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert preview.status_code == 200, preview.text
    session = client.get(url).json()
    assert session["status"] == "ready_for_action", session
    assert client.get("/api/v1/schedule-versions/" + version["id"]).json()["state"] == "draft"
    published = client.post(
        url + "/confirm",
        json={"expected_revision": session["revision"]},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert published.status_code == 200, published.text
    assert client.get("/api/v1/schedule-versions/" + version["id"]).json()["state"] == "published"
