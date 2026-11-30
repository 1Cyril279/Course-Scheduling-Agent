"""Business regressions discovered through the real browser and school Qwen."""

from __future__ import annotations

import copy

import pytest
from jsonschema import Draft202012Validator

from backend.modules.ai_intake.normalization import cover_explicit_weekly_facts, normalize_semantic
from backend.modules.ai_intake.semantic import empty_semantic_draft, semantic_json_schema
from backend.services.dialogue import guard_extraction, merge_draft


@pytest.mark.parametrize("word", ["4", "四"])
def test_explicit_total_survives_a_model_omission(word):
    draft = empty_semantic_draft()
    source = f"给高一1班数学排课，教师张伟工号T002，数学每周{word}节，每次1节；教师周课时上限16。"
    recovered = cover_explicit_weekly_facts(draft, source)
    assert recovered["course_patterns"][0]["weekly_lessons"] == 4
    assert recovered["course_patterns"][0]["class_names"] == ["高一1班"]
    assert not recovered["unresolved"]
    assert not list(Draft202012Validator(semantic_json_schema()).iter_errors(recovered))


def test_correction_uses_new_total_and_does_not_treat_capacity_as_course():
    draft = empty_semantic_draft()
    recovered = cover_explicit_weekly_facts(draft, "高一1班数学周总课时由5节改为4节。")
    assert recovered["course_patterns"][0]["weekly_lessons"] == 4
    capacity = cover_explicit_weekly_facts(draft, "数学教师张老师每周最多16节")
    assert not capacity["course_patterns"]


def test_another_course_cannot_hide_an_unsupported_weekly_statement():
    draft = empty_semantic_draft()
    recovered = cover_explicit_weekly_facts(draft, "高一1班数学每周4节；英语高一2班每周5节。")
    assert recovered["course_patterns"][0]["weekly_lessons"] == 4
    assert recovered["unresolved"]
    assert "5节" in recovered["unresolved"][0]["reason"]
    ambiguous = cover_explicit_weekly_facts(draft, "高一1班和高一2班数学每周4节。")
    assert ambiguous["unresolved"]
    assert not ambiguous["course_patterns"]


@pytest.mark.parametrize("singles", [0, 1])
def test_consecutive_contract_preserves_zero(singles):
    draft = empty_semantic_draft()
    draft["rule_intents"] = [
        {
            "rule_type": "consecutive",
            "hardness": "hard",
            "course_refs": [{"class_name": "高一1班", "subject_name": "数学"}],
            "parameters": {
                "weekly_count": 2,
                "consecutive_length": 2,
                "single_lesson_count": singles,
            },
        }
    ]
    normalized = normalize_semantic(draft)
    assert normalized["rule_intents"][0]["parameters"] == {
        "block_length": 2,
        "block_occurrences_per_week": 2,
        "single_occurrences_per_week": singles,
    }
    assert not list(Draft202012Validator(semantic_json_schema()).iter_errors(normalized))
    draft["course_patterns"] = [
        {
            "grade": "高一",
            "class_names": ["高一1班"],
            "subject_name": "数学",
            "teacher_name": None,
            "room_name": None,
            "weekly_lessons": 4 + singles,
            "duration": 40,
        }
    ]
    assert normalize_semantic(draft)["course_patterns"][0]["duration"] == 1


def test_empty_time_concepts_clear_but_nonempty_unknown_preferences_block():
    draft = empty_semantic_draft()
    draft["course_patterns"] = [
        {
            "grade": "高一",
            "class_names": ["高一1班"],
            "subject_name": "数学",
            "teacher_name": None,
            "room_name": None,
            "weekly_lessons": 4,
            "duration": 1,
            "time_preferences": {"preferred_slots": [], "avoid_slots": []},
        }
    ]
    normalized = normalize_semantic(draft)
    assert normalized["course_patterns"][0]["time_preferences"] == {}
    wrong = copy.deepcopy(draft)
    wrong["course_patterns"][0]["time_preferences"]["preferred_slots"] = ["4:6"]
    assert list(Draft202012Validator(semantic_json_schema()).iter_errors(normalize_semantic(wrong)))
    previous = copy.deepcopy(normalized)
    previous["course_patterns"][0]["time_preferences"] = {"morning": "preferred"}
    merged = merge_draft(previous, normalized, source="取消数学时间偏好", message_id="clear")
    assert merged["course_patterns"][0]["time_preferences"] == {}


def test_conflicting_aliases_are_not_silently_overwritten():
    draft = empty_semantic_draft()
    draft["rule_intents"] = [
        {"rule_type": "consecutive", "parameters": {"block_length": 2, "consecutive_length": 3}}
    ]
    assert normalize_semantic(draft)["unresolved"]


def test_explicit_no_new_policies_overrides_spurious_model_configuration():
    draft = empty_semantic_draft()
    draft.update(
        schedule_definition={"profile_key": "weekday"},
        grouping_policy={"grouping_mode": "class"},
        course_priority_scheme={"enabled": False},
    )
    draft["rule_intents"] = [{"rule_type": "consecutive"}]
    result = guard_extraction(
        draft,
        "使用本学期现有作息，无连堂规则。不需要走班，无课程重要性或时间偏好。已确认教师负载、教室分配、软偏好、走班配置和排课范围，无额外限制。",
    )
    assert result["schedule_definition"] is None
    assert result["grouping_policy"] is None
    assert result["course_priority_scheme"] is None
    assert not result["rule_intents"]
    assert set(result["reviewed_categories"]) == {
        "teacher_limits",
        "room_policy",
        "preferences",
        "walking",
        "scope",
    }
    assert result["additional_restrictions_confirmed"]


def test_whole_term_does_not_expand_explicit_class_scope_to_whole_school():
    draft = empty_semantic_draft()
    draft["schedule_scope"] = {
        "type": "all",
        "grades": ["高二"],
        "class_names": ["高二验收演示班"],
        "all_term": True,
    }
    corrected = guard_extraction(draft, "只排高二验收演示班，整个学期。")
    assert corrected["schedule_scope"]["type"] == "class"
    assert corrected["schedule_scope"]["all_term"] is True
    unchanged = guard_extraction(draft, "全校排课，整个学期。")
    assert unchanged["schedule_scope"]["type"] == "all"


def test_conflicting_scope_blocks_before_confirmation(authenticated_client):
    from types import SimpleNamespace

    from sqlalchemy import select

    from backend.infrastructure.database import SessionLocal
    from backend.infrastructure.models import Term
    from backend.services.ai_session import compile_semantic

    draft = empty_semantic_draft()
    draft["schedule_scope"] = {
        "type": "all",
        "grades": ["高一"],
        "class_names": ["高一1班"],
        "all_term": True,
    }
    with SessionLocal() as db:
        term = db.scalar(select(Term))
        job = SimpleNamespace(id="scope-audit", school_id=term.school_id, term_id=term.id)
        _, findings, _ = compile_semantic(db, job, draft)
        assert any(row["code"] == "scope.invalid" for row in findings)


def test_single_lesson_request_cannot_introduce_double_lesson_composition():
    draft = empty_semantic_draft()
    draft["rule_intents"] = [
        {
            "rule_type": "consecutive",
            "parameters": {
                "block_length": 2,
                "block_occurrences_per_week": 2,
                "single_occurrences_per_week": 1,
            },
        }
    ]
    assert guard_extraction(draft, "高一1班数学每周5节，每次1节。")["rule_intents"] == []
    assert guard_extraction(draft, "数学每周5节，连堂2次，其余每次1节。")["rule_intents"]


def test_single_course_policy_cannot_change_a_teachers_global_permission():
    draft = empty_semantic_draft()
    draft["teacher_assignments"] = [{"teacher_name": "张伟", "allow_double_period": False}]
    result = guard_extraction(draft, "教师张伟工号T002，数学每周4节，每次1节，无连堂规则。")
    assert result["teacher_assignments"][0]["allow_double_period"] is None
    explicit = guard_extraction(draft, "教师张伟不允许连堂")
    assert explicit["teacher_assignments"][0]["allow_double_period"] is False


@pytest.mark.parametrize(
    "source",
    [
        "不新增走班。",
        "不新增教师、教室、课程或走班。",
        "无需走班。",
        "取消自动编班。",
    ],
)
def test_declining_grouping_clears_an_old_proposal_even_when_delta_omits_it(source):
    previous = empty_semantic_draft()
    previous["grouping_policy"] = {"grades": ["高一"], "max_size": 56}
    previous["class_groups"] = [{"grade": "高一", "class_names": ["高一1班"]}]
    previous["students"] = [{"student_no": "s1"}]
    incoming = empty_semantic_draft()
    merged = merge_draft(
        previous, guard_extraction(incoming, source), source=source, message_id="decline"
    )
    assert merged["grouping_policy"] is None
    assert merged["class_groups"] == previous["class_groups"]
    assert merged["students"] == previous["students"]
    # Ordinary omission still retains a requested policy; a later explicit
    # request can create a new proposal after cancellation.
    assert merge_draft(previous, incoming, source="继续", message_id="continue")["grouping_policy"]
    requested = merge_draft(
        merged,
        {"grouping_policy": previous["grouping_policy"]},
        source="请自动编班",
        message_id="request",
    )
    assert requested["grouping_policy"] == previous["grouping_policy"]


def test_single_period_is_not_a_daily_limit_or_a_new_schedule():
    draft = empty_semantic_draft()
    draft["schedule_definition"] = {"profiles": [{"key": "copied-context"}]}
    draft["rule_intents"] = [{"rule_type": "daily_maximum", "parameters": {"maximum": 1}}]
    source = "只给高一1班数学排课，每周5节，每次1节，不新增走班。"
    guarded = guard_extraction(draft, source)
    assert guarded["schedule_definition"] is None
    assert guarded["rule_intents"] == []
    assert guard_extraction(draft, "数学每天最多1节")["rule_intents"] == draft["rule_intents"]
    assert guard_extraction(draft, "新建作息，周一至周五每天5节")["schedule_definition"]


def test_reusing_schedule_cancels_a_previous_definition_but_omission_preserves_it():
    previous = empty_semantic_draft()
    previous["schedule_definition"] = {"profiles": [{"key": "proposal"}]}
    delta = empty_semantic_draft()
    assert (
        merge_draft(previous, delta, source="沿用已有作息", message_id="reuse")[
            "schedule_definition"
        ]
        is None
    )
    assert merge_draft(previous, delta, source="继续", message_id="continue")["schedule_definition"]


@pytest.mark.parametrize("class_name", ["高一1班", "高二验收演示班"])
def test_weekly_total_with_comma_and_a_literal_named_class(class_name):
    draft = empty_semantic_draft()
    draft["course_patterns"] = [{"class_names": [class_name], "subject_name": "数学"}]
    recovered = cover_explicit_weekly_facts(draft, f"只给{class_name}数学排课，每周5节，每次1节。")
    assert recovered["course_patterns"][0]["weekly_lessons"] == 5
    assert not recovered["unresolved"]
    unsupported = cover_explicit_weekly_facts(draft, "数学每周5节。")
    assert unsupported["unresolved"]  # A model row alone cannot establish the user's class scope.


@pytest.mark.parametrize("singles", [0, 1])
def test_mixed_consecutive_plan_uses_total_not_duration_modulo(client, singles):
    from types import SimpleNamespace

    from sqlalchemy import select

    from backend.infrastructure.database import SessionLocal
    from backend.infrastructure.models import AdminClass, CourseRequirement, Subject, Term
    from backend.services.ai_session import compile_semantic

    with SessionLocal() as db:
        term = db.scalar(select(Term))
        job = SimpleNamespace(id="unpersisted-audit", school_id=term.school_id, term_id=term.id)
        requirement = db.scalar(
            select(CourseRequirement)
            .join(Subject, CourseRequirement.subject_id == Subject.id)
            .join(AdminClass, CourseRequirement.target_id == AdminClass.id)
            .where(Subject.code == "MATH", AdminClass.name == "高一1班")
        )
        requirement.time_preferences = {"obsolete_band": "avoid"}
        draft = empty_semantic_draft()
        draft["course_patterns"] = [
            {
                "grade": "高一",
                "class_names": ["高一1班"],
                "subject_name": "数学",
                "teacher_name": "张伟",
                "room_name": "高一1班",
                "weekly_lessons": 4 + singles,
                "duration": 2,
            }
        ]
        draft["rule_intents"] = [
            {
                "rule_type": "consecutive",
                "hardness": "hard",
                "course_refs": [{"class_name": "高一1班", "subject_name": "数学"}],
                "parameters": {
                    "block_length": 2,
                    "block_occurrences_per_week": 2,
                    "single_occurrences_per_week": singles,
                },
            }
        ]
        plan, findings, _ = compile_semantic(db, job, draft)
        assert plan["courses"][0]["weekly_lessons"] == 4 + singles
        assert plan["courses"][0]["duration"] == 1
        assert plan["courses"][0]["time_preferences"] == {"obsolete_band": "avoid"}
        assert any(f["code"] == "course.time_band_invalid" for f in findings)
        draft["course_patterns"][0]["time_preferences"] = {}
        cleared, cleared_findings, _ = compile_semantic(db, job, draft)
        assert cleared["courses"][0]["time_preferences"] == {}
        assert not any(f["code"] == "course.time_band_invalid" for f in cleared_findings)
        assert not any(
            f["code"] in {"rule.invalid", "rule.consecutive_total", "course.lesson_pattern"}
            for f in findings
        )


def test_intake_updates_consecutive_composition_and_solves_both_totals(
    authenticated_client, monkeypatch
):
    from uuid import uuid4

    from sqlalchemy import select

    from backend.infrastructure.database import SessionLocal
    from backend.infrastructure.models import (
        AdminClass,
        CourseRequirement,
        RuleRecord,
        Subject,
        Teacher,
    )
    from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
    from backend.modules.ai_intake.domain import ModelUsage, StructuredModelResult
    from tests.conftest import write_headers

    client, csrf = authenticated_client
    term = client.get("/api/v1/terms").json()[0]
    with SessionLocal() as db:
        target = db.scalar(select(AdminClass).where(AdminClass.name == "高一1班"))
        subject = db.scalar(select(Subject).where(Subject.code == "MATH"))
        requirement = db.scalar(
            select(CourseRequirement).where(
                CourseRequirement.target_id == target.id, CourseRequirement.subject_id == subject.id
            )
        )
        requirement_id, old_weekly, old_duration = (
            requirement.id,
            requirement.weekly_lessons,
            requirement.duration,
        )
        old_preferences = copy.deepcopy(requirement.time_preferences)
        requirement.time_preferences = {"obsolete_band": "avoid"}
        teacher = db.get(Teacher, requirement.teacher_id)
        teacher_id, old_permission = teacher.id, teacher.allow_double_period
        teacher.allow_double_period = True
        before_rules = {r.id: (r.parameters, r.revision) for r in db.scalars(select(RuleRecord))}
        db.commit()
    profile = client.post(
        "/api/v1/ai/providers",
        json={
            "kind": "custom",
            "name": "连堂回归",
            "base_url": "https://model.example/v1",
            "models_url": "https://model.example/v1/models",
            "model": "replay",
            "api_key": "test-only",
        },
        headers=write_headers(csrf, idempotency_key=str(uuid4())),
    )
    assert profile.status_code == 200
    try:
        for singles in (0, 1):
            draft = empty_semantic_draft()
            draft["course_patterns"] = [
                {
                    "grade": "高一",
                    "class_names": ["高一1班"],
                    "subject_name": "数学",
                    "teacher_name": "张伟",
                    "room_name": "高一1班",
                    "weekly_lessons": 4 + singles,
                    "duration": 2,
                    "time_preferences": {},
                }
            ]
            draft["rule_intents"] = [
                {
                    "rule_type": "consecutive",
                    "hardness": "hard",
                    "course_refs": [{"class_name": "高一1班", "subject_name": "数学"}],
                    "parameters": {
                        "block_length": 2,
                        "block_occurrences_per_week": 2,
                        "single_occurrences_per_week": singles,
                    },
                }
            ]
            draft["schedule_scope"] = {
                "type": "class",
                "grades": ["高一"],
                "class_names": ["高一1班"],
                "all_term": True,
                "effective_from": None,
                "effective_to": None,
            }
            draft["reviewed_categories"] = [
                "teacher_limits",
                "room_policy",
                "preferences",
                "walking",
                "scope",
            ]
            draft["additional_restrictions_confirmed"] = True
            monkeypatch.setattr(
                OpenAICompatibleAdapter,
                "structure",
                lambda self, config, payload=draft, **kwargs: StructuredModelResult(
                    payload=payload, usage=ModelUsage()
                ),
            )
            created = client.post(
                "/api/v1/ai/intake-sessions",
                data={
                    "term_id": term["id"],
                    "provider_profile_id": profile.json()["id"],
                    "text_input": (
                        f"高一1班数学每周{4 + singles}节，本学期全部，全部确认，无额外限制。"
                    ),
                },
                headers=write_headers(csrf, idempotency_key=str(uuid4())),
            )
            assert created.status_code == 200, created.text
            session = client.get(f"/api/v1/ai/intake-sessions/{created.json()['id']}").json()
            assert session["status"] == "ready_for_confirmation", session
            confirmed = client.post(
                f"/api/v1/ai/intake-sessions/{session['id']}/confirm",
                json={"expected_revision": session["revision"]},
                headers=write_headers(csrf, idempotency_key=str(uuid4())),
            )
            assert confirmed.status_code == 200, confirmed.text
            with SessionLocal() as db:
                assert db.get(CourseRequirement, requirement_id).time_preferences == {}
            completed = client.get(f"/api/v1/ai/intake-sessions/{session['id']}").json()
            assert completed["result_version_id"], completed
            entries = client.get(
                f"/api/v1/schedule-versions/{completed['result_version_id']}"
            ).json()["entries"]
            assert sorted(
                e["duration"] for e in entries if e["requirement_id"] == requirement_id
            ) == ([2, 2] if singles == 0 else [1, 2, 2])
    finally:
        with SessionLocal() as db:
            record = db.get(CourseRequirement, requirement_id)
            record.weekly_lessons, record.duration = old_weekly, old_duration
            record.time_preferences = old_preferences
            db.get(Teacher, teacher_id).allow_double_period = old_permission
            for rule in db.scalars(select(RuleRecord)):
                if rule.id not in before_rules:
                    db.delete(rule)
                else:
                    rule.parameters, rule.revision = before_rules[rule.id]
            db.commit()
