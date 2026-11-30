from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.api.app import app
from backend.api.security import hash_password
from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import (
    AdminClass,
    AIConversionJob,
    CoursePriorityScheme,
    CourseRequirement,
    IdempotencyRecord,
    OutboxMessage,
    Room,
    ScheduleEntry,
    ScheduleJob,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    Teacher,
    User,
)
from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
from backend.modules.ai_intake.domain import ModelUsage, StructuredModelResult
from backend.modules.ai_intake.semantic import empty_semantic_draft
from backend.shared.errors import DomainError
from tests.conftest import write_headers

REVIEWED_CATEGORIES = ["teacher_limits", "room_policy", "preferences", "walking", "scope"]
FULL_TERM_SCOPE = {
    "type": "all",
    "grades": [],
    "class_names": [],
    "effective_from": None,
    "effective_to": None,
    "all_term": True,
}


@pytest.fixture(autouse=True)
def cleanup_created_intake_schedule_artifacts():
    models = (
        AIConversionJob,
        ScheduleEntry,
        ScheduleJob,
        SchedulePlan,
        ScheduleSnapshot,
        ScheduleVersion,
        IdempotencyRecord,
        OutboxMessage,
    )
    with SessionLocal() as db:
        existing_ids = {
            model: set(db.scalars(select(model.id)))
            for model in models
        }

    yield

    with SessionLocal() as db:
        created_ids = {
            model: set(db.scalars(select(model.id))) - existing_ids[model]
            for model in models
        }
        version_ids = created_ids[ScheduleVersion]
        if version_ids:
            db.execute(delete(ScheduleEntry).where(ScheduleEntry.version_id.in_(version_ids)))
        for model in (
            ScheduleVersion,
            ScheduleJob,
            ScheduleSnapshot,
            SchedulePlan,
            AIConversionJob,
            IdempotencyRecord,
            OutboxMessage,
        ):
            ids = created_ids[model]
            if ids:
                db.execute(delete(model).where(model.id.in_(ids)))
        db.commit()


def _provider(client, csrf: str) -> str:
    response = client.post(
        "/api/v1/ai/providers",
        json={
            "kind": "custom",
            "protocol": "openai_chat",
            "name": f"v4 测试 {uuid4().hex[:8]}",
            "base_url": "https://model.example/v1",
            "models_url": "https://model.example/v1/models",
            "model": "replay-model",
            "api_key": "test-only",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _patch_replies(monkeypatch, drafts: list[dict]) -> list[dict]:
    replies = [deepcopy(draft) for draft in drafts]

    def replay(self, config, **kwargs):
        return StructuredModelResult(payload=replies.pop(0), usage=ModelUsage())

    monkeypatch.setattr(OpenAICompatibleAdapter, "structure", replay)
    return replies


def _base_draft(
    *,
    scope: dict | None = None,
    restrictions_confirmed: bool = True,
    capacity: int | None = 16,
    teacher_name: str = "张伟",
    employee_no: str | None = "T002",
    priority_scheme: dict | None = None,
) -> dict:
    draft = empty_semantic_draft()
    draft["class_groups"] = [
        {"grade": "高一", "class_names": ["高一1班"], "class_type": "普通班", "selections": []}
    ]
    draft["teacher_assignments"] = [
        {
            "teacher_name": teacher_name,
            "employee_no": employee_no,
            "grade": "高一",
            "subject_name": "数学",
            "class_names": ["高一1班"],
            "weekly_capacity": capacity,
            "declared_weekly_periods": None,
            "max_daily_periods": None,
            "max_consecutive_periods": None,
            "allow_double_period": None,
            "preferred_slots": [],
            "unavailable_slots": [],
        }
    ]
    draft["rooms"] = [
        {
            "name": "高一1班",
            "room_type": "普通教室",
            "capacity": 56,
            "allows_walking": True,
            "unavailable_slots": [],
        }
    ]
    draft["course_patterns"] = [
        {
            "grade": "高一",
            "class_names": ["高一1班"],
            "subject_name": "数学",
            "teacher_name": teacher_name,
            "room_name": "高一1班",
            "weekly_lessons": 5,
            "duration": 1,
            "candidate_teacher_names": [],
            "candidate_room_names": [],
            "importance_tier": "A",
            "time_preferences": {},
        }
    ]
    draft["reviewed_categories"] = list(REVIEWED_CATEGORIES)
    draft["schedule_scope"] = deepcopy(scope)
    draft["additional_restrictions_confirmed"] = restrictions_confirmed
    draft["course_priority_scheme"] = deepcopy(priority_scheme)
    return draft


def _source_text(*, include_scope: bool = True, include_restrictions: bool = True) -> str:
    text = "安排高一1班数学每周5节，由张伟任教，张伟每周最多16节。"
    if include_scope:
        text += "排课范围为本学期全部。"
    if include_restrictions:
        text += "无额外限制。"
    return text


def _start_session(
    client, csrf: str, term_id: str, provider_id: str, text: str
) -> tuple[str, dict]:
    response = client.post(
        "/api/v1/ai/intake-sessions",
        data={
            "term_id": term_id,
            "provider_profile_id": provider_id,
            "text_input": text,
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert response.status_code == 200, response.text
    url = "/api/v1/ai/intake-sessions/" + response.json()["id"]
    return url, client.get(url).json()


def _send_answer(client, csrf: str, url: str, session: dict, content: str):
    return client.post(
        url + "/messages",
        json={
            "expected_revision": session["revision"],
            "question_ids": [item["id"] for item in session["questions"]],
            "content": content,
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )


def _term_id(client) -> tuple[str, dict]:
    term = client.get("/api/v1/terms").json()[0]
    return term["id"], term


def test_session_recovers_truncated_response_before_compiling(authenticated_client, monkeypatch):
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    draft = _base_draft(scope=deepcopy(FULL_TERM_SCOPE))
    calls = []

    def replay(self, config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise DomainError("ai.response_truncated", "模型输出被截断", status=502)
        payload = {field: draft[field] for field in kwargs["json_schema"]["properties"]}
        return StructuredModelResult(payload=payload, usage=ModelUsage(3, 2, 5))

    monkeypatch.setattr(OpenAICompatibleAdapter, "structure", replay)
    provider_id = _provider(client, csrf)
    _, session = _start_session(client, csrf, term_id, provider_id, _source_text())
    assert session["status"] != "failed", session
    assert len(calls) == 3
    assert session["semantic_draft"]["course_patterns"][0]["weekly_lessons"] == 5
    assert session["semantic_draft"]["schedule_scope"] == FULL_TERM_SCOPE
    with SessionLocal() as db:
        job = db.get(AIConversionJob, session["id"])
        assert job.input_tokens == 6
        assert job.output_tokens == 4


def test_failed_batch_keeps_previous_session_facts(authenticated_client, monkeypatch):
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    draft = empty_semantic_draft()
    draft["class_groups"] = [
        {"grade": "高一", "class_names": ["高一1班"], "class_type": None, "selections": []}
    ]
    _patch_replies(monkeypatch, [draft])
    provider_id = _provider(client, csrf)
    url, session = _start_session(client, csrf, term_id, provider_id, "排高一1班的课")
    before = deepcopy(session["semantic_draft"])
    calls = []

    def replay(self, config, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise DomainError("ai.response_truncated", "模型输出被截断", status=502)
        if len(calls) == 2:
            incoming = empty_semantic_draft()
            incoming["class_groups"] = [
                {"grade": "高一", "class_names": ["高一2班"],
                 "class_type": None, "selections": []}
            ]
            return StructuredModelResult(
                payload={field: incoming[field] for field in kwargs["json_schema"]["properties"]},
                usage=ModelUsage(),
            )
        raise DomainError("ai.upstream_auth", "认证失败", status=502)

    monkeypatch.setattr(OpenAICompatibleAdapter, "structure", replay)
    response = _send_answer(client, csrf, url, session, "也安排高一2班")
    assert response.status_code == 200, response.text
    failed = client.get(url).json()
    assert failed["status"] == "failed"
    assert failed["semantic_draft"] == before


@pytest.mark.parametrize(
    ("capacity", "finding_code"),
    [
        (None, "teacher.capacity_missing"),
        (0, "teacher.capacity_invalid"),
        (-1, "teacher.capacity_invalid"),
    ],
)
def test_missing_or_nonpositive_teacher_capacity_blocks_confirmation(
    authenticated_client,
    monkeypatch,
    capacity: int | None,
    finding_code: str,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    teacher_name = f"容量检查教师{uuid4().hex[:6]}"
    draft = _base_draft(
        scope=deepcopy(FULL_TERM_SCOPE),
        restrictions_confirmed=True,
        capacity=capacity,
        teacher_name=teacher_name,
        employee_no=None,
    )
    _patch_replies(monkeypatch, [draft])
    provider_id = _provider(client, csrf)
    source = f"安排高一1班数学每周5节，由{teacher_name}任教。"
    if capacity is not None:
        source += f"{teacher_name}每周最多{capacity}节。"
    source += "本学期全部，无额外限制。"

    url, session = _start_session(client, csrf, term_id, provider_id, source)

    assert session["status"] == "awaiting_answer"
    assert finding_code in {item["code"] for item in session["findings"]}
    assert session["schedule_job_id"] is None
    assert session["questions"]


def test_short_teacher_capacity_answer_resolves_the_blocking_question(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    teacher_name = f"容量回复{uuid4().hex[:6]}老师"
    initial = _base_draft(
        scope=deepcopy(FULL_TERM_SCOPE),
        restrictions_confirmed=True,
        capacity=None,
        teacher_name=teacher_name,
        employee_no=None,
    )
    answer = empty_semantic_draft()
    answer["teacher_assignments"] = [
        {
            **initial["teacher_assignments"][0],
            "weekly_capacity": 18,
        }
    ]
    replies = _patch_replies(monkeypatch, [initial, answer])
    provider_id = _provider(client, csrf)

    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        f"安排高一1班数学每周5节，由{teacher_name}任教。本学期全部，无额外限制。",
    )
    assert session["status"] == "awaiting_answer"
    assert "teacher.capacity_missing" in {item["code"] for item in session["findings"]}

    response = _send_answer(client, csrf, url, session, f"{teacher_name}18节")
    assert response.status_code == 200, response.text
    session = client.get(url).json()

    assert "teacher.capacity_missing" not in {item["code"] for item in session["findings"]}
    assert session["compiled_plan"]["teachers"][0]["weekly_capacity"] == 18
    assert not replies


def test_scope_dates_and_absence_of_extra_restrictions_need_explicit_answers(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, term = _term_id(client)
    initial = _base_draft(scope=None, restrictions_confirmed=False)
    no_restrictions = empty_semantic_draft()
    no_restrictions["additional_restrictions_confirmed"] = True
    full_term = empty_semantic_draft()
    full_term["additional_restrictions_confirmed"] = True
    full_term["schedule_scope"] = deepcopy(FULL_TERM_SCOPE)
    replies = _patch_replies(monkeypatch, [initial, no_restrictions, full_term])
    provider_id = _provider(client, csrf)

    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=False, include_restrictions=False)
        + "教室、课程偏好和选科走班均按现有设置。",
    )
    initial_codes = {item["code"] for item in session["findings"]}
    assert session["status"] == "awaiting_answer"
    assert "scope.missing" in initial_codes
    assert "restrictions.unconfirmed" in initial_codes

    answered_restrictions = _send_answer(client, csrf, url, session, "没有其他限制。")
    assert answered_restrictions.status_code == 200, answered_restrictions.text
    session = client.get(url).json()
    codes_after_restrictions = {item["code"] for item in session["findings"]}
    assert session["status"] == "awaiting_answer"
    assert "restrictions.unconfirmed" not in codes_after_restrictions
    assert "scope.missing" in codes_after_restrictions

    answered_scope = _send_answer(client, csrf, url, session, "本学期全部。")
    assert answered_scope.status_code == 200, answered_scope.text
    session = client.get(url).json()
    assert session["status"] == "ready_for_confirmation", session
    assert not session["findings"]
    assert session["compiled_plan"]["schedule_scope"]["effective_from"] == term["starts_on"]
    assert session["compiled_plan"]["schedule_scope"]["effective_to"] == term["ends_on"]
    assert not replies


def test_confirm_persists_user_selected_scope_dates_on_schedule_plan(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, term = _term_id(client)
    term_start = date.fromisoformat(term["starts_on"])
    term_end = date.fromisoformat(term["ends_on"])
    effective_from = term_start + timedelta(days=7)
    effective_to = term_end - timedelta(days=7)
    suffix = uuid4().hex[:8]
    class_name = f"高一日期回归班-{suffix}"
    teacher_name = f"日期回归教师-{suffix}"
    room_name = f"日期回归教室-{suffix}"
    scope = {
        "type": "grade",
        "grades": ["高一"],
        "class_names": [],
        "effective_from": effective_from.isoformat(),
        "effective_to": effective_to.isoformat(),
        "all_term": False,
    }
    draft = _base_draft(scope=scope, teacher_name=teacher_name, employee_no=None)
    draft["class_groups"][0]["class_names"] = [class_name]
    draft["teacher_assignments"][0]["class_names"] = [class_name]
    draft["rooms"][0]["name"] = room_name
    draft["course_patterns"][0]["class_names"] = [class_name]
    draft["course_patterns"][0]["room_name"] = room_name
    _patch_replies(monkeypatch, [draft])
    provider_id = _provider(client, csrf)
    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=False, include_restrictions=True)
        + f"本次排课范围从{effective_from.isoformat()}到{effective_to.isoformat()}。",
    )
    assert session["status"] == "ready_for_confirmation", session.get("findings")
    monkeypatch.setattr("backend.api.ai_session_routes.dispatch_local_outbox", lambda *args: None)

    confirmed = client.post(
        url + "/confirm",
        json={"expected_revision": session["revision"]},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as db:
        job = db.get(AIConversionJob, session["id"])
        assert job is not None and job.schedule_plan_id
        plan = db.get(SchedulePlan, job.schedule_plan_id)
        assert plan is not None
        actual_effective_from = plan.effective_from
        actual_effective_to = plan.effective_to
        target = db.scalar(
            select(AdminClass).where(
                AdminClass.school_id == job.school_id,
                AdminClass.term_id == term_id,
                AdminClass.name == class_name,
            )
        )
        teacher = db.scalar(
            select(Teacher).where(
                Teacher.school_id == job.school_id,
                Teacher.name == teacher_name,
            )
        )
        room = db.scalar(
            select(Room).where(
                Room.school_id == job.school_id,
                Room.name == room_name,
            )
        )
        if target is not None:
            db.execute(
                delete(CourseRequirement).where(
                    CourseRequirement.target_type == "admin_class",
                    CourseRequirement.target_id == target.id,
                )
            )
            db.delete(target)
        if teacher is not None:
            db.delete(teacher)
        if room is not None:
            db.delete(room)
        db.commit()
    assert actual_effective_from == effective_from
    assert actual_effective_to == effective_to


@pytest.mark.parametrize(
    "scope_dates",
    [
        lambda start, end: {
            "effective_from": (start - timedelta(days=1)).isoformat(),
            "effective_to": end.isoformat(),
        },
        lambda start, end: {
            "effective_to": (end + timedelta(days=1)).isoformat(),
        },
        lambda start, end: {
            "effective_from": (start + timedelta(days=7)).isoformat(),
            "effective_to": (start + timedelta(days=6)).isoformat(),
        },
    ],
)
def test_confirm_rejects_out_of_term_or_reversed_payload_scope_dates(
    authenticated_client,
    monkeypatch,
    scope_dates,
) -> None:
    client, csrf = authenticated_client
    term_id, term = _term_id(client)
    term_start = date.fromisoformat(term["starts_on"])
    term_end = date.fromisoformat(term["ends_on"])
    _patch_replies(
        monkeypatch,
        [_base_draft(scope=deepcopy(FULL_TERM_SCOPE))],
    )
    provider_id = _provider(client, csrf)
    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=True, include_restrictions=True),
    )
    assert session["status"] == "ready_for_confirmation", session

    invalid_scope = {"type": "grade", "grades": ["高一"], **scope_dates(term_start, term_end)}
    rejected = client.post(
        url + "/confirm",
        json={"expected_revision": session["revision"], "scope": invalid_scope},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == "schedule.effective_range_invalid"
    assert client.get(url).json()["schedule_plan_id"] is None


def test_confirm_defaults_a_missing_scope_date_to_the_term_boundary(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, term = _term_id(client)
    term_start = date.fromisoformat(term["starts_on"])
    term_end = date.fromisoformat(term["ends_on"])
    effective_from = term_start + timedelta(days=7)
    suffix = uuid4().hex[:8]
    class_name = f"高一日期默认班-{suffix}"
    teacher_name = f"日期默认教师-{suffix}"
    room_name = f"日期默认教室-{suffix}"
    draft = _base_draft(
        scope=deepcopy(FULL_TERM_SCOPE),
        teacher_name=teacher_name,
        employee_no=None,
    )
    draft["class_groups"][0]["class_names"] = [class_name]
    draft["teacher_assignments"][0]["class_names"] = [class_name]
    draft["rooms"][0]["name"] = room_name
    draft["course_patterns"][0]["class_names"] = [class_name]
    draft["course_patterns"][0]["room_name"] = room_name
    _patch_replies(
        monkeypatch,
        [draft],
    )
    provider_id = _provider(client, csrf)
    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=True, include_restrictions=True),
    )
    monkeypatch.setattr("backend.api.ai_session_routes.dispatch_local_outbox", lambda *args: None)

    confirmed = client.post(
        url + "/confirm",
        json={
            "expected_revision": session["revision"],
            "scope": {
                "type": "grade",
                "grades": ["高一"],
                "effective_from": effective_from.isoformat(),
            },
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )

    assert confirmed.status_code == 200, confirmed.text
    with SessionLocal() as db:
        job = db.get(AIConversionJob, session["id"])
        assert job is not None and job.schedule_plan_id
        plan = db.get(SchedulePlan, job.schedule_plan_id)
        assert plan is not None
        actual_effective_from = plan.effective_from
        actual_effective_to = plan.effective_to
        target = db.scalar(
            select(AdminClass).where(
                AdminClass.school_id == job.school_id,
                AdminClass.term_id == term_id,
                AdminClass.name == class_name,
            )
        )
        teacher = db.scalar(
            select(Teacher).where(
                Teacher.school_id == job.school_id,
                Teacher.name == teacher_name,
            )
        )
        room = db.scalar(
            select(Room).where(
                Room.school_id == job.school_id,
                Room.name == room_name,
            )
        )
        if target is not None:
            db.execute(
                delete(CourseRequirement).where(
                    CourseRequirement.target_type == "admin_class",
                    CourseRequirement.target_id == target.id,
                )
            )
            db.delete(target)
        if teacher is not None:
            db.delete(teacher)
        if room is not None:
            db.delete(room)
        db.commit()
    assert actual_effective_from == effective_from
    assert actual_effective_to == term_end


@pytest.mark.parametrize(
    ("scope", "expected_code"),
    [
        ({"type": "unknown"}, "schedule.scope_invalid"),
        ({"type": "grade", "grades": []}, "schedule.scope_invalid"),
        ({"type": "grade", "grades": ["不存在年级"]}, "entity.reference_invalid"),
        ({"type": "class", "class_names": []}, "schedule.scope_invalid"),
        ({"type": "class", "class_names": ["不存在班级"]}, "entity.reference_invalid"),
        ({"type": "all", "grades": ["高一"]}, "schedule.scope_invalid"),
    ],
)
def test_admin_confirmation_rejects_invalid_final_scope_values(
    authenticated_client,
    monkeypatch,
    scope: dict,
    expected_code: str,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    _patch_replies(
        monkeypatch,
        [_base_draft(scope=deepcopy(FULL_TERM_SCOPE))],
    )
    provider_id = _provider(client, csrf)
    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=True, include_restrictions=True),
    )
    assert session["status"] == "ready_for_confirmation", session

    rejected = client.post(
        url + "/confirm",
        json={"expected_revision": session["revision"], "scope": scope},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == expected_code
    assert client.get(url).json()["schedule_plan_id"] is None


def test_three_irrelevant_answers_leave_questions_blocking(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    empty = empty_semantic_draft()
    _patch_replies(monkeypatch, [empty, empty, empty, empty])
    provider_id = _provider(client, csrf)

    url, session = _start_session(client, csrf, term_id, provider_id, "请帮我整理这份排课资料。")
    assert session["status"] == "awaiting_answer"

    for answer in ("随便", "继续", "先说别的"):
        response = _send_answer(client, csrf, url, session, answer)
        assert response.status_code == 200, response.text
        session = client.get(url).json()

    assert session["status"] == "awaiting_answer"
    assert session["schedule_job_id"] is None
    assert session["questions"]
    assert any(item["needs_manual_edit"] for item in session["questions"])


def test_message_rejects_stale_revision_and_question_ids(authenticated_client, monkeypatch) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    _patch_replies(monkeypatch, [empty_semantic_draft()])
    provider_id = _provider(client, csrf)
    url, session = _start_session(client, csrf, term_id, provider_id, "请整理排课资料。")
    questions = [item["id"] for item in session["questions"]]

    stale_revision = client.post(
        url + "/messages",
        json={
            "expected_revision": session["revision"] - 1,
            "question_ids": questions,
            "content": "继续。",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert stale_revision.status_code == 409
    assert stale_revision.json()["code"] == "revision.conflict"

    stale_question = client.post(
        url + "/messages",
        json={
            "expected_revision": session["revision"],
            "question_ids": ["expired-question"],
            "content": "继续。",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert stale_question.status_code == 409
    assert stale_question.json()["code"] == "ai.question_stale"
    current = client.get(url).json()
    assert current["revision"] == session["revision"]
    assert current["status"] == "awaiting_answer"


def test_continuing_v3_session_upgrades_without_losing_existing_facts(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    initial = empty_semantic_draft()
    initial["class_groups"] = [
        {"grade": "高一", "class_names": ["高一1班"], "class_type": "普通班", "selections": []}
    ]
    legacy = deepcopy(initial)
    legacy["schema_version"] = 3
    for key in ("schedule_scope", "additional_restrictions_confirmed", "course_priority_scheme"):
        legacy.pop(key)
    _patch_replies(monkeypatch, [initial, empty_semantic_draft()])
    provider_id = _provider(client, csrf)
    url, session = _start_session(client, csrf, term_id, provider_id, "排高一1班的课。")
    session_id = session["id"]

    with SessionLocal() as db:
        job = db.get(AIConversionJob, session_id)
        assert job is not None
        job.schema_version = 3
        job.semantic_draft = deepcopy(legacy)
        job.compiled_plan = {
            **job.compiled_plan,
            "schema_version": 3,
        }
        db.commit()

    legacy_session = client.get(url).json()
    assert legacy_session["semantic_draft"]["schema_version"] == 3
    response = _send_answer(client, csrf, url, legacy_session, "无额外限制。")
    assert response.status_code == 200, response.text
    upgraded = client.get(url).json()

    assert upgraded["semantic_draft"]["schema_version"] == 4
    assert upgraded["semantic_draft"]["class_groups"] == legacy["class_groups"]
    with SessionLocal() as db:
        job = db.get(AIConversionJob, session_id)
        assert job is not None
        assert job.schema_version == 4


def test_old_v3_ready_session_can_still_be_confirmed(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    term_id, _ = _term_id(client)
    complete = _base_draft(scope=deepcopy(FULL_TERM_SCOPE), restrictions_confirmed=True)
    _patch_replies(monkeypatch, [complete])
    provider_id = _provider(client, csrf)
    url, session = _start_session(
        client,
        csrf,
        term_id,
        provider_id,
        _source_text(include_scope=True, include_restrictions=True),
    )
    assert session["status"] == "ready_for_confirmation", session

    with SessionLocal() as db:
        job = db.get(AIConversionJob, session["id"])
        assert job is not None
        legacy_draft = deepcopy(job.semantic_draft)
        legacy_draft["schema_version"] = 3
        for key in (
            "schedule_scope",
            "additional_restrictions_confirmed",
            "course_priority_scheme",
        ):
            legacy_draft.pop(key, None)
        legacy_plan = dict(job.compiled_plan)
        legacy_plan["schema_version"] = 3
        legacy_plan.pop("schedule_scope", None)
        legacy_plan.pop("course_priority_scheme", None)
        job.schema_version = 3
        job.semantic_draft = legacy_draft
        job.compiled_plan = legacy_plan
        db.commit()

    legacy_session = client.get(url).json()
    assert legacy_session["semantic_draft"]["schema_version"] == 3
    confirmed = client.post(
        url + "/confirm",
        json={"expected_revision": legacy_session["revision"]},
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert confirmed.status_code == 200, confirmed.text
    result = client.get(url).json()
    assert result["schedule_job_id"]
    assert result["result_version_id"]
    assert result["status"] in {"completed", "scheduling"}
    version = client.get("/api/v1/schedule-versions/" + result["result_version_id"])
    assert version.status_code == 200, version.text
    assert version.json()["state"] == "draft"


def _priority_proposal() -> dict:
    return {
        "tiers": [
            {"code": "A", "name": "A类课程", "rank": 1, "weight": 9, "color": "#4f5bd5"},
            {"code": "B", "name": "B类课程", "rank": 2, "weight": 5, "color": "#477ca8"},
            {"code": "C", "name": "C类课程", "rank": 3, "weight": 2, "color": "#5f8d79"},
            {"code": "D", "name": "D类课程", "rank": 4, "weight": 1, "color": "#8a7d66"},
        ]
    }


def test_school_priority_proposal_needs_its_own_confirmation(
    authenticated_client,
    monkeypatch,
) -> None:
    client, csrf = authenticated_client
    school_id = client.get("/api/v1/me").json()["school_id"]
    term_id, _ = _term_id(client)
    with SessionLocal() as db:
        scheme = db.scalar(
            select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == school_id)
        )
        assert scheme is not None
        old_tiers = deepcopy(scheme.tiers)
        old_revision = scheme.revision

    try:
        draft = _base_draft(
            scope=deepcopy(FULL_TERM_SCOPE),
            restrictions_confirmed=True,
            priority_scheme=_priority_proposal(),
        )
        _patch_replies(monkeypatch, [draft])
        provider_id = _provider(client, csrf)
        url, session = _start_session(
            client,
            csrf,
            term_id,
            provider_id,
            _source_text(include_scope=True, include_restrictions=True),
        )
        assert session["status"] == "ready_for_confirmation", session
        assert session["compiled_plan"]["course_priority_scheme"] == _priority_proposal()

        missing_confirmation = client.post(
            url + "/confirm",
            json={"expected_revision": session["revision"]},
            headers=write_headers(csrf, idempotency_key=str(uuid4())),
        )
        assert missing_confirmation.status_code == 409
        assert missing_confirmation.json()["code"] == "ai.priority_confirmation_required"
        assert client.get(url).json()["schedule_job_id"] is None

        monkeypatch.setattr(
            "backend.api.ai_session_routes.dispatch_local_outbox", lambda *args: None
        )
        confirmed = client.post(
            url + "/confirm",
            json={
                "expected_revision": session["revision"],
                "confirm_shared_priority": True,
            },
            headers=write_headers(csrf, idempotency_key=str(uuid4())),
        )
        assert confirmed.status_code == 200, confirmed.text
        result = client.get(url).json()
        assert result["schedule_job_id"]
        with SessionLocal() as db:
            scheme = db.scalar(
                select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == school_id)
            )
            assert scheme is not None
            assert scheme.tiers[0]["weight"] == 9
    finally:
        with SessionLocal() as db:
            scheme = db.scalar(
                select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == school_id)
            )
            assert scheme is not None
            scheme.tiers = old_tiers
            scheme.revision = old_revision
            db.commit()


def test_shared_priority_confirmation_requires_data_manage_permission(
    authenticated_client,
    monkeypatch,
) -> None:
    admin_client, _ = authenticated_client
    school_id = admin_client.get("/api/v1/me").json()["school_id"]
    username = f"grade-scheduler-{uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(
            User(
                school_id=school_id,
                username=username,
                display_name="年级排课测试",
                role="grade_scheduler",
                grade_scope=["高一"],
                password_hash=hash_password("grade-password"),
            )
        )
        db.commit()

    complete = _base_draft(
        scope=deepcopy(FULL_TERM_SCOPE),
        restrictions_confirmed=True,
        priority_scheme=_priority_proposal(),
    )
    _patch_replies(monkeypatch, [complete])
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "grade-password", "school_id": school_id},
        )
        assert login.status_code == 200, login.text
        csrf = login.json()["csrf_token"]
        term_id, _ = _term_id(client)
        provider_id = _provider(client, csrf)
        url, session = _start_session(
            client,
            csrf,
            term_id,
            provider_id,
            _source_text(include_scope=True, include_restrictions=True),
        )
        assert session["status"] == "ready_for_confirmation", session

        denied = client.post(
            url + "/confirm",
            json={
                "expected_revision": session["revision"],
                "confirm_shared_priority": True,
            },
            headers=write_headers(csrf, idempotency_key=str(uuid4())),
        )

    assert denied.status_code == 403
    assert denied.json()["code"] == "auth.forbidden"


@pytest.mark.parametrize(
    ("compiled_scope", "payload_scope"),
    [
        (deepcopy(FULL_TERM_SCOPE), None),
        (
            {
                "type": "grade",
                "grades": ["高一"],
                "class_names": [],
                "effective_from": None,
                "effective_to": None,
                "all_term": True,
            },
            {"type": "grade", "grades": ["高二"]},
        ),
        (
            {
                "type": "grade",
                "grades": ["高一"],
                "class_names": [],
                "effective_from": None,
                "effective_to": None,
                "all_term": True,
            },
            {"type": "all"},
        ),
    ],
)
def test_grade_scheduler_cannot_expand_ai_intake_scope_at_confirmation(
    monkeypatch,
    compiled_scope: dict,
    payload_scope: dict | None,
) -> None:
    with TestClient(app) as admin_client:
        admin_login = admin_client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert admin_login.status_code == 200, admin_login.text
        school_id = admin_login.json()["school_id"]
    username = f"grade-intake-{uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(
            User(
                school_id=school_id,
                username=username,
                display_name="AI会话年级权限测试",
                role="grade_scheduler",
                grade_scope=["高一"],
                password_hash=hash_password("grade-password"),
            )
        )
        db.commit()

    draft = _base_draft(scope=deepcopy(compiled_scope))
    _patch_replies(monkeypatch, [draft])
    with TestClient(app) as grade_client:
        login = grade_client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "grade-password", "school_id": school_id},
        )
        assert login.status_code == 200, login.text
        csrf = login.json()["csrf_token"]
        term_id, _ = _term_id(grade_client)
        provider_id = _provider(grade_client, csrf)
        url, session = _start_session(
            grade_client,
            csrf,
            term_id,
            provider_id,
            _source_text(include_scope=True, include_restrictions=True),
        )
        assert session["status"] == "ready_for_confirmation", session
        payload = {"expected_revision": session["revision"]}
        if payload_scope is not None:
            payload["scope"] = payload_scope
        denied = grade_client.post(
            url + "/confirm",
            json=payload,
            headers=write_headers(csrf, idempotency_key=str(uuid4())),
        )

    assert denied.status_code == 403
    assert denied.json()["code"] == "auth.grade_forbidden"
