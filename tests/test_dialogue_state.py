"""Replay deterministic dialogue policy separately from live model evaluation."""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from backend.modules.ai_intake.semantic import empty_semantic_draft, semantic_json_schema
from backend.services.dialogue import digest, guard_extraction, merge_draft, question_queue


def teacher(**changes):
    row = dict(
        teacher_name="张老师",
        employee_no="T1",
        grade="高一",
        subject_name="数学",
        class_names=["高一1班"],
        weekly_capacity=None,
        unavailable_slots=[],
    )
    row.update(changes)
    return row


def test_empty_draft_matches_current_contract():
    Draft202012Validator(semantic_json_schema()).validate(empty_semantic_draft())


def test_actual_invalid_period_is_asked_before_generic_policy_reviews():
    findings = [
        {"code": f"review.{kind}", "detail": kind, "title": "请确认排课政策"}
        for kind in ["teacher_limits", "room_policy", "preferences", "walking", "scope"]
    ]
    findings.append(
        {"code": "rule.slot_out_of_range", "detail": "周三第8节不存在", "title": "节次不存在"}
    )
    questions, _ = question_queue(findings, {}, "digest")
    assert questions[0]["code"] == "rule.slot_out_of_range"


@pytest.mark.parametrize("answer", ["核实容量为48人", "按48人更新", "教室容量以48人为准"])
def test_explicit_user_resolution_clears_only_matching_generated_conflict(answer):
    previous = {"rooms": [{"name": "高一4班教室", "capacity": 46}]}
    conflicted = merge_draft(
        previous,
        {"rooms": [{"name": "高一4班教室", "capacity": 48}]},
        source="另一个文件写48人",
        message_id="m1",
    )
    assert conflicted["rooms"][0]["capacity"] == 46
    conflicted["unresolved"].append({"field": "schedule_scope", "reason": "日期待定"})
    resolved = merge_draft(
        conflicted,
        {"rooms": [{"name": "高一4班教室", "capacity": 48}]},
        source=answer,
        message_id="m2",
    )
    assert resolved["rooms"][0]["capacity"] == 48
    assert resolved["unresolved"] == [{"field": "schedule_scope", "reason": "日期待定"}]


def test_semantic_teacher_contract_includes_algorithm_constraints():
    draft = empty_semantic_draft()
    draft["teacher_assignments"] = [
        teacher(
            weekly_capacity=18,
            declared_weekly_periods=16,
            max_daily_periods=5,
            max_consecutive_periods=3,
            allow_double_period=False,
            preferred_slots=["0:1"],
        )
    ]

    Draft202012Validator(semantic_json_schema()).validate(draft)


def test_short_named_teacher_capacity_answer_survives_guard_and_merge():
    previous = {"teacher_assignments": [teacher()]}
    answer = {**teacher(), "weekly_capacity": 18}

    guarded = guard_extraction({"teacher_assignments": [answer]}, "张老师18节")
    merged = merge_draft(previous, guarded, source="张老师18节", message_id="m2")

    assert merged["teacher_assignments"][0]["weekly_capacity"] == 18


def test_bare_capacity_answer_requires_a_capacity_question():
    extracted = {"teacher_assignments": [teacher(weekly_capacity=18)]}

    assert (
        guard_extraction(extracted, "18节", capacity_answer_expected=True)["teacher_assignments"][
            0
        ]["weekly_capacity"]
        == 18
    )
    assert guard_extraction(extracted, "18节")["teacher_assignments"][0]["weekly_capacity"] is None


@pytest.mark.parametrize("source", ["本学期全部", "整个学期", "整学期", "全学期"])
def test_whole_term_answer_survives_scope_guard(source):
    scope = {
        "type": "grade",
        "grades": ["高二"],
        "class_names": ["高二验收演示班"],
        "effective_from": None,
        "effective_to": None,
        "all_term": True,
    }

    guarded = guard_extraction({"schedule_scope": scope}, source)

    assert guarded["schedule_scope"] == scope


@pytest.mark.parametrize(
    "source",
    [
        "数学每周四节",
        "数学一周4节",
        "高一数学周课时4",
        "数学每次两连堂，共四节",
        "张老师教数学，每周四节",
        "数学周一两节周三两节",
        "这门数学课每周四课时",
        "给高一1班安排数学四节",
        "把数学改成每周四节",
        "数学总共四节课",
    ],
)
def test_course_hours_never_become_teacher_capacity(source):
    row = teacher()
    row["weekly_capacity"] = 4
    guarded = guard_extraction({"teacher_assignments": [row]}, source)
    assert guarded["teacher_assignments"][0]["weekly_capacity"] is None


@pytest.mark.parametrize(
    "source",
    [
        "周五下午，具体节次未知",
        "周五下午节次未定",
        "周三上午时间不确定",
        "周五下午尚未确定",
        "周二上午待定",
        "周四节次未知",
        "周一时间未定",
        "张老师周五下午不排课，节次待定",
        "周三上午不确定",
        "周五下午未知",
    ],
)
def test_unknown_time_cannot_generate_periods(source):
    row = teacher()
    row["unavailable_slots"] = ["4:6"]
    guarded = guard_extraction({"teacher_assignments": [row]}, source)
    assert guarded["teacher_assignments"][0]["unavailable_slots"] == []
    assert guarded["unresolved"][0]["raw_text"] == source


@pytest.mark.parametrize("source", ["补充教室", "没有新增资料", "先说别的", "继续", "老师稍后补充"])
def test_unrelated_answer_preserves_facts(source):
    previous = empty_semantic_draft()
    previous["teacher_assignments"] = [teacher()]
    next_draft = merge_draft(previous, empty_semantic_draft(), source=source, message_id="m2")
    assert next_draft["teacher_assignments"] == previous["teacher_assignments"]


def test_explicit_change_replaces_selection_and_has_provenance():
    initial = {
        "class_groups": [
            {"grade": "高一", "class_names": ["高一1班"], "selections": ["物理", "化学"]}
        ]
    }
    change = {
        "class_groups": [
            {"grade": "高一", "class_names": ["高一1班"], "selections": ["历史", "政治"]}
        ]
    }
    result = merge_draft(initial, change, source="选科改为历史政治", message_id="m2")
    assert result["class_groups"][0]["selections"] == ["历史", "政治"]
    assert result["_changes"][0]["source_message_id"] == "m2"
    assert result["_changes"][0]["state"] == "proposed"


def test_omitted_identity_uses_unique_match_but_same_name_is_ambiguous():
    first = teacher()
    second = {**first, "employee_no": "T2", "grade": "高二"}
    answer = {**first, "employee_no": None, "grade": None, "weekly_capacity": 18}
    merged = merge_draft(
        {"teacher_assignments": [first]},
        {"teacher_assignments": [answer]},
        source="最多18节",
        message_id="m2",
    )
    assert len(merged["teacher_assignments"]) == 1
    assert merged["teacher_assignments"][0]["weekly_capacity"] == 18
    ambiguous = merge_draft(
        {"teacher_assignments": [first, second]},
        {"teacher_assignments": [answer]},
        source="最多18节",
        message_id="m2",
    )
    assert len(ambiguous["teacher_assignments"]) == 2
    assert ambiguous["unresolved"][0]["field"] == "teacher_assignments.identity"


def test_conflicting_answer_blocks_until_explicit_correction():
    original = {"rooms": [{"name": "101", "capacity": 40}]}
    update = {"rooms": [{"name": "101", "capacity": 50}]}
    conflict = merge_draft(original, update, source="101有50座", message_id="m2")
    assert conflict["rooms"][0]["capacity"] == 40
    assert conflict["unresolved"]
    correction = {**update, "resolved_fields": [conflict["unresolved"][0]["field"]]}
    fixed = merge_draft(conflict, correction, source="更正为50座", message_id="m3")
    assert fixed["rooms"][0]["capacity"] == 50
    assert not fixed["unresolved"]


def test_stuck_questions_remain_blocking_and_resolved_questions_disappear():
    findings = [{"code": "room.capacity", "title": "缺容量", "detail": "101有多少座位？"}]
    tracking = {}
    ids = []
    for _ in range(3):
        questions, tracking = question_queue(findings, tracking, digest({}))
        ids.append(questions[0]["id"])
    assert len(set(ids)) == 1
    assert questions[0]["needs_manual_edit"]
    assert tracking["unresolved_count"] == 1
    assert question_queue([], tracking, digest({"capacity": 40}))[0] == []


def test_delete_needs_explicit_instruction():
    original = {"rooms": [{"name": "101", "capacity": 40}]}
    deletion = {"deletions": [{"section": "rooms", "match": {"name": "101"}}]}
    assert merge_draft(original, deletion, source="继续", message_id="m2")["rooms"]
    assert not merge_draft(original, deletion, source="删除101", message_id="m3")["rooms"]
