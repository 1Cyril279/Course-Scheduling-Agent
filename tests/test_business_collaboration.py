from __future__ import annotations

from copy import deepcopy
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook
from sqlalchemy import select

from backend.infrastructure.models import (
    AIConversionJob,
    CourseRequirement,
    RuleRecord,
    ScheduleEntry,
    SchedulePlan,
    ScheduleSnapshot,
)
from backend.modules.ai_intake.adapters.documents import LocalDocumentExtractor
from backend.modules.ai_intake.semantic import empty_semantic_draft
from backend.services.ai_session import compile_semantic
from backend.services.business_sources import source_findings, workbook_facts
from backend.services.conversation_actions import action_context, execute_action, prepare_action
from backend.services.dialogue import guard_extraction
from backend.services.preference_overrides import apply_preference_overrides, override_rules
from backend.shared.errors import DomainError
from tests.test_collaborative_scheduling import timetable as timetable


def intake_job(version, actor):
    return AIConversionJob(
        id=str(uuid4()),
        school_id=version.school_id,
        term_id=version.term_id,
        created_by=actor.id,
        compiled_plan={"active_version_id": version.id},
        schedule_job_id="",
    )


def test_xlsx_and_word_keep_row_and_paragraph_provenance_and_hide_student_rows():
    workbook = Workbook()
    courses = workbook.active
    courses.title = "course_requirements"
    courses.append(["subject_code", "target_name", "weekly_lessons"])
    courses.append(["MATH", "高二1班", 5])
    students = workbook.create_sheet("students")
    students.append(["student_no", "name", "admin_class_name"])
    students.append(["private-001", "private-student", "高二1班"])
    memberships = workbook.create_sheet("teaching_class_memberships")
    memberships.append(["teaching_class_name", "student_no"])
    memberships.append(["高二物理教学班", "private-member-001"])
    fixed = workbook.create_sheet("固定时段")
    fixed.append(["行政班", "科目代码", "星期", "节次"])
    fixed.append(["高二1班", "MATH", "周三", 8])
    data = BytesIO()
    workbook.save(data)
    facts = workbook_facts(data.getvalue(), "课程.xlsx")
    assert facts["courses"][0]["source_ref"] == "课程.xlsx 工作表 course_requirements 第 2 行"
    assert facts["constraints"][0]["source_ref"] == "课程.xlsx 工作表 固定时段 第 2 行"
    document = LocalDocumentExtractor().extract(data.getvalue(), "课程.xlsx", "xlsx")
    extracted = "\n".join(segment.text for segment in document.segments)
    assert "第 2 行" in extracted
    assert "private-001" not in extracted and "private-student" not in extracted
    assert "private-member-001" not in extracted
    word = Document()
    word.add_paragraph("本次拟将高二1班数学调整为每周6节。")
    data = BytesIO()
    word.save(data)
    parsed = LocalDocumentExtractor().extract(data.getvalue(), "业务.docx", "docx")
    assert parsed.segments[0].source_ref == "业务.docx 正文第 1 段"
    draft = {
        "_business_sources": facts,
        "_source_locations": [
            {"source_ref": segment.source_ref, "raw_text": segment.text}
            for segment in parsed.segments
        ],
    }
    findings = source_findings(draft, "按附件资料排课")
    assert findings[0]["code"] == "source.weekly_lessons_conflict"
    assert len(findings[0]["sources"]) == 2
    assert findings[0]["related_entities"][0]["label"] == "高二1班数学"
    assert not source_findings(draft, "采用表格口径，每周5节；尚未正式调整。")
    assert draft["course_patterns"][0]["weekly_lessons"] == 5
    assert not source_findings(draft, "无额外限制")


def test_scope_cannot_be_inferred_from_a_roster_or_blank_effective_dates():
    draft = {
        "_business_sources": {
            "scopes": [
                {
                    "class_name": "一班",
                    "effective_from": None,
                    "effective_to": None,
                    "source_ref": "申请.xlsx 业务需求 第 2 行",
                }
            ]
        }
    }
    assert source_findings(draft, "请按申请排课")[0]["code"] == "source.scope_ambiguous"
    assert source_findings(draft, "高一1班")
    assert not source_findings(draft, "确认范围为高一1班，日期采用本学期全部。")


def test_roster_extraction_without_worksheet_dimensions_counts_rows_locally():
    import re

    workbook = Workbook()
    students = workbook.active
    students.append(["student_no", "name", "admin_class_name"])
    students.append(["private-001", "private-student", "高一1班"])
    members = workbook.create_sheet("members")
    members.append(["student_no", "teaching_class_name"])
    members.append(["private-001", "物理教学班"])
    original = BytesIO()
    workbook.save(original)
    stripped = BytesIO()
    with ZipFile(original) as source, ZipFile(stripped, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/"):
                content = re.sub(rb"<dimension[^>]*/>", b"", content)
            target.writestr(item, content)
    result = LocalDocumentExtractor().extract(stripped.getvalue(), "名册.xlsx", "xlsx")
    assert len(result.segments) == 2
    assert all("共 1 行" in item.text for item in result.segments)
    assert all("private-001" not in item.text for item in result.segments)
    assert all("private-student" not in item.text for item in result.segments)


def test_conflicting_course_sources_identify_the_existing_requirement(timetable):
    from backend.infrastructure.models import AdminClass, Subject

    db, version, actor, _ = timetable
    requirement = db.scalar(select(CourseRequirement))
    target = db.get(AdminClass, requirement.target_id)
    subject = db.get(Subject, requirement.subject_id)
    draft = empty_semantic_draft()
    draft["_business_sources"] = {
        "courses": [
            {
                "class_name": target.name,
                "subject_name": subject.name,
                "weekly_lessons": 5,
                "source_ref": "课程.xlsx course_requirements 第 2 行",
            }
        ]
    }
    draft["_source_locations"] = [
        {
            "source_ref": "申请.docx 正文第 2 段",
            "raw_text": f"{target.name}{subject.name}拟调整为每周6节。",
        }
    ]
    _, findings, _ = compile_semantic(db, intake_job(version, actor), draft)
    conflict = next(item for item in findings if item["code"] == "source.weekly_lessons_conflict")
    assert conflict["related_entities"] == [
        {
            "type": "course_requirement",
            "id": requirement.id,
            "label": target.name + subject.name,
        }
    ]
    assert len(conflict["sources"]) == 2


def test_pending_weekly_hours_are_blocking_even_with_existing_verified_course(timetable):
    db, version, actor, _ = timetable
    draft = empty_semantic_draft()
    draft["course_patterns"] = [
        {"class_names": ["高一1班"], "subject_name": "数学", "weekly_lessons": 5}
    ]
    draft = guard_extraction(draft, "高一1班数学每周课时待定。")
    _, findings, _ = compile_semantic(db, intake_job(version, actor), draft)
    assert any(item["code"] == "semantic.unresolved" for item in findings)


def test_fixed_time_conflict_and_invalid_period_use_existing_course_relationships(timetable):
    db, version, actor, _ = timetable
    requirements = list(db.scalars(select(CourseRequirement)))
    left = requirements[0]
    from backend.infrastructure.models import AdminClass, Subject

    target = AdminClass(
        school_id=version.school_id,
        term_id=version.term_id,
        name="高一2班",
        grade="高一",
        student_count=0,
    )
    db.add(target)
    db.flush()
    right = CourseRequirement(
        school_id=version.school_id,
        term_id=version.term_id,
        subject_id=left.subject_id,
        target_type="admin_class",
        target_id=target.id,
        teacher_id=left.teacher_id,
        room_id=left.room_id,
        weekly_lessons=1,
        duration=1,
    )
    db.add(right)
    db.flush()

    refs = [
        {
            "class_name": db.get(AdminClass, row.target_id).name,
            "subject_name": db.get(Subject, row.subject_id).name,
        }
        for row in (left, right)
    ]
    draft = empty_semantic_draft()
    draft["rule_intents"] = [
        {
            "rule_type": "fixed_time",
            "hardness": "hard",
            "course_refs": [ref],
            "parameters": {"slot": "0:1", "occurrence": 1},
        }
        for ref in refs
    ]
    draft["evidence"] = [{"source_ref": "安排.xlsx 固定时段 第 2–3 行"}]
    draft["_business_sources"] = {
        "constraints": [
            {**ref, "source_ref": f"安排.xlsx 工作表 固定时段 第 {index + 2} 行"}
            for index, ref in enumerate(refs)
        ]
    }
    _, findings, _ = compile_semantic(db, intake_job(version, actor), draft)
    finding = next(item for item in findings if item["code"] == "rule.fixed_teacher_conflict")
    assert finding["sources"] and finding["related_entities"]
    assert {item["source_ref"] for item in finding["sources"]} == {
        "安排.xlsx 工作表 固定时段 第 2 行",
        "安排.xlsx 工作表 固定时段 第 3 行",
    }
    draft["rule_intents"][0]["parameters"]["slot"] = "2:99"
    _, findings, _ = compile_semantic(db, intake_job(version, actor), draft)
    assert any(item["code"] == "rule.slot_out_of_range" for item in findings)


def test_reusing_teacher_does_not_rewrite_equivalent_slot_attributes(timetable):
    from backend.infrastructure.models import AdminClass, Subject, Teacher

    db, version, actor, _ = timetable
    requirement = db.scalars(select(CourseRequirement)).first()
    teacher = db.get(Teacher, requirement.teacher_id)
    teacher.preferred_slots = ["0:1"]
    teacher.unavailable_slots = ["4:13"]
    db.flush()
    draft = empty_semantic_draft()
    draft["teacher_assignments"] = [
        {
            "teacher_name": teacher.name,
            "employee_no": teacher.employee_no,
            "grade": "高一",
            "subject_name": db.get(Subject, requirement.subject_id).name,
            "class_names": [db.get(AdminClass, requirement.target_id).name],
        }
    ]
    plan, _, _ = compile_semantic(db, intake_job(version, actor), draft)
    row = next(row for row in plan["teachers"] if row["existing_id"] == teacher.id)
    assert row["preferred_slots"] == teacher.preferred_slots == ["0:1"]
    assert row["unavailable_slots"] == teacher.unavailable_slots == ["4:13"]


@pytest.mark.parametrize("mode", ["manual_and_locked", "locked_only", "none"])
def test_natural_replan_requires_choice_and_creates_a_separate_plan_with_preferences(
    timetable, mode
):
    db, version, actor, _ = timetable
    job = intake_job(version, actor)
    snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
    band = next(iter(action_context(db, job)["time_bands"]))
    requirement = snapshot.payload["requirements"][0]
    changes = {
        "courses": [
            {
                "requirement_id": requirement["id"],
                "time_preferences": {band: {"policy": "avoid", "priority": 2}},
            }
        ],
        "rules": [],
    }
    candidate, text = prepare_action(db, job, {"action": "replan", "preference_changes": changes})
    assert candidate["preservation_required"] and "保留全部人工安排" in text
    with pytest.raises(DomainError) as missing:
        execute_action(db, job, candidate, actor.id)
    assert missing.value.code == "ai.preservation_required"
    candidate["payload"]["preservation_mode"] = mode
    result = execute_action(db, job, candidate, actor.id)
    plan = db.get(SchedulePlan, job.schedule_plan_id)
    assert plan.base_version_id == version.id and plan.base_revision == version.revision
    assert plan.preservation_mode == mode and result["schedule_job_id"]
    updated = db.get(ScheduleSnapshot, db.get(type(snapshot), snapshot.id).id)
    assert updated.payload == snapshot.payload  # Original snapshot was not edited.
    new_snapshot = db.scalar(select(ScheduleSnapshot).where(ScheduleSnapshot.plan_id == plan.id))
    row = next(
        item for item in new_snapshot.payload["requirements"] if item["id"] == requirement["id"]
    )
    assert row["time_preferences"][band] == {"policy": "avoid", "priority": 2}
    original = db.get(CourseRequirement, requirement["id"])
    assert original.time_preferences.get(band) != {"policy": "avoid", "priority": 2}
    # Repeating an old preview after a manual edit is rejected before creating another job.
    entry = db.scalar(select(ScheduleEntry).where(ScheduleEntry.version_id == version.id))
    entry.locked = True
    with pytest.raises(DomainError) as stale:
        execute_action(db, job, candidate, actor.id)
    assert stale.value.code == "ai.action_stale"


def test_soft_changes_cannot_modify_hard_rules_or_forbidden_time_bands(timetable):
    db, version, actor, _ = timetable
    snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
    band = next(str(key) for slot in snapshot.payload["slots"] for key in slot["time_band_ids"])
    requirement = snapshot.payload["requirements"][0]
    plan = SchedulePlan(
        school_id=version.school_id,
        term_id=version.term_id,
        scope={
            "preference_changes": {
                "courses": [
                    {"requirement_id": requirement["id"], "time_preferences": {band: "neutral"}}
                ]
            }
        },
    )
    payload = deepcopy(snapshot.payload)
    payload["requirements"][0]["time_preferences"][band] = {"policy": "forbidden", "priority": 5}
    with pytest.raises(DomainError) as hard:
        apply_preference_overrides(db, plan, payload)
    assert hard.value.code == "ai.hard_rule_immutable"
    rule = RuleRecord(id="hard", hardness="hard", parameters={}, rule_type="fixed_time")
    plan.scope = {"preference_changes": {"rules": [{"rule_id": "hard", "enabled": False}]}}
    with pytest.raises(DomainError) as hard:
        override_rules(db, plan, [rule])
    assert hard.value.code == "ai.hard_rule_immutable"


def test_six_lessons_cannot_all_fit_five_preferred_starts():
    from dataclasses import replace

    from backend.modules.academic.domain import Slot
    from backend.modules.rules.domain import RuleDefinition
    from backend.modules.scheduling.domain import SessionDemand
    from backend.solver.cp_sat import CpSatSolver
    from backend.solver.ports import SolverInput
    from backend.solver.validator import ScheduleValidator

    slots = tuple(
        Slot(day=day, period_id=str(sequence), sequence=sequence)
        for day in range(5)
        for sequence in range(1, 3)
    )
    template = SessionDemand(
        id="math-0",
        requirement_id="math",
        occurrence=0,
        teacher_id="teacher",
        target_type="admin_class",
        target_id="class",
        student_ids=frozenset({"student"}),
        room_id="room",
        room_type="普通",
        duration=1,
        walking_group_id=None,
        allowed_slot_indexes=tuple(range(10)),
        rule_ids=frozenset({"prefer-first"}),
    )
    problem = SolverInput(
        slots=slots,
        demands=tuple(
            replace(template, id=f"math-{index}", occurrence=index) for index in range(6)
        ),
        rules=(
            RuleDefinition(
                id="prefer-first",
                schema_version=1,
                rule_type="slot_preference",
                scope={"type": "requirement", "requirement_ids": ["math"]},
                hardness="soft",
                weight_level=4,
                parameters={"slots": [f"{day}:1" for day in range(5)]},
            ),
        ),
        time_limit_seconds=5,
    )
    solution = CpSatSolver().solve(problem)
    assert solution.complete and len(solution.sessions) == 6
    result = ScheduleValidator().validate_solution(problem, solution.sessions)
    assert not any(item.level == "hard" for item in result)
    assert any(item.code == "rule.slot_preference" and item.level == "soft" for item in result)
