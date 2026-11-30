from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database import Base
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Period,
    Room,
    ScheduleConfig,
    ScheduleEntry,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    School,
    Student,
    Subject,
    Teacher,
    Term,
    User,
)
from backend.services.scheduling import _solver_input, create_snapshot, inherited_schedule_notes
from backend.shared.errors import DomainError


@pytest.fixture
def preservation_context(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    monkeypatch.setattr(
        "backend.services.scheduling.calculate_readiness",
        lambda *_args, **_kwargs: {"can_schedule": True, "issues": []},
    )

    school = School(name="保留模式测试学校")
    db.add(school)
    db.flush()
    user = User(
        school_id=school.id,
        username="preservation-test",
        display_name="测试管理员",
        password_hash="unused",
        role="system_admin",
        grade_scope=[],
    )
    db.add(user)
    term = Term(
        school_id=school.id,
        academic_year="2026—2027",
        semester="测试学期",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 1, 31),
        teaching_days=[0, 1],
        active=True,
    )
    db.add(term)
    db.flush()

    definition = {
        "profiles": [
            {
                "key": "test",
                "name": "测试作息",
                "blocks": [
                    {
                        "key": f"p{sequence}",
                        "name": f"第{sequence}节",
                        "kind": "lesson",
                        "starts_at": f"{7 + sequence:02d}:00",
                        "duration_minutes": 40,
                        "segment": "morning",
                        "schedulable": True,
                        "start_mode": "any",
                        "can_chain_next": sequence < 3,
                    }
                    for sequence in range(1, 3)
                ],
            }
        ],
        "assignments": [{"day": day, "profile_key": "test", "enabled": True} for day in range(2)],
        "time_bands": [],
    }
    config = ScheduleConfig(
        school_id=school.id,
        term_id=term.id,
        name="测试作息",
        version=1,
        state="published",
        definition=definition,
        created_by=user.id,
        published_by=user.id,
    )
    db.add(config)
    db.flush()
    periods = [
        Period(
            school_id=school.id,
            term_id=term.id,
            schedule_config_id=config.id,
            profile_key="test",
            block_key=f"p{sequence}",
            sequence=sequence,
            name=f"第{sequence}节",
            starts_at=f"{7 + sequence:02d}:00",
            ends_at=f"{7 + sequence:02d}:40",
            segment="morning",
            kind="lesson",
            duration_minutes=40,
            schedulable=True,
            start_mode="any",
            can_chain_next=sequence < 2,
        )
        for sequence in range(1, 3)
    ]
    db.add_all(periods)
    subject = Subject(school_id=school.id, code="MATH", name="数学", importance_tier="A")
    teachers = [
        Teacher(
            school_id=school.id,
            employee_no=f"T{index:03}",
            name=f"教师{index}",
            subject_code="MATH",
            weekly_capacity=10,
            grade_ids=["高一"],
        )
        for index in range(1, 4)
    ]
    rooms = [
        Room(school_id=school.id, name=f"教室{index}", room_type="普通教室", capacity=50)
        for index in range(1, 4)
    ]
    db.add_all([subject, *teachers, *rooms])
    db.flush()
    admin_class = AdminClass(
        school_id=school.id,
        term_id=term.id,
        name="高一1班",
        grade="高一",
        class_type="普通班",
        student_count=1,
    )
    db.add(admin_class)
    db.flush()
    student = Student(
        school_id=school.id,
        student_no="S1",
        name="学生1",
        admin_class_id=admin_class.id,
    )
    db.add(student)
    db.flush()
    requirements = [
        CourseRequirement(
            school_id=school.id,
            term_id=term.id,
            subject_id=subject.id,
            target_type="admin_class",
            target_id=admin_class.id,
            teacher_id=teachers[index].id,
            room_id=rooms[index].id,
            weekly_lessons=1,
            duration=1,
            resource_options={
                "teacher_ids": [teacher.id for teacher in teachers],
                "room_ids": [room.id for room in rooms],
            },
        )
        for index in range(2)
    ]
    db.add_all(requirements)
    db.flush()
    db.commit()
    values = {
        "db": db,
        "school": school,
        "user": user,
        "term": term,
        "periods": periods,
        "teachers": teachers,
        "rooms": rooms,
        "requirements": requirements,
    }
    yield values
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def make_base_version(
    context: dict[str, object],
    *,
    locked: bool = False,
    manual_fields: list[str] | None = None,
    teacher_index: int = 0,
) -> ScheduleVersion:
    db = context["db"]
    user = context["user"]
    term = context["term"]
    school = context["school"]
    requirement = context["requirements"][0]
    period = context["periods"][0]
    teacher = context["teachers"][teacher_index]
    room = context["rooms"][teacher_index]
    version = ScheduleVersion(
        school_id=school.id,
        term_id=term.id,
        name="基础版本",
        state="draft",
        created_by=user.id,
    )
    db.add(version)
    db.flush()
    db.add(
        ScheduleEntry(
            school_id=school.id,
            version_id=version.id,
            requirement_id=requirement.id,
            occurrence=0,
            day=0,
            period_id=period.id,
            teacher_id=teacher.id,
            target_type=requirement.target_type,
            target_id=requirement.target_id,
            room_id=room.id,
            duration=1,
            locked=locked,
            notes={"manual_fields": manual_fields or [], "source": "test"},
        )
    )
    db.flush()
    return version


def make_plan(
    context: dict[str, object],
    version: ScheduleVersion,
    *,
    preservation_mode: str | None,
    scope: dict[str, object] | None = None,
    base_revision: int | None = None,
) -> SchedulePlan:
    db = context["db"]
    plan = SchedulePlan(
        school_id=context["school"].id,
        term_id=context["term"].id,
        name="测试重排",
        scope=scope or {"type": "all", "grades": []},
        profile="preserve_base",
        base_version_id=version.id,
        base_revision=base_revision if base_revision is not None else version.revision,
        preservation_mode=preservation_mode,
        preserve_locked=True,
        effective_from=date(2026, 9, 1),
        effective_to=date(2027, 1, 31),
        created_by=context["user"].id,
    )
    db.add(plan)
    db.flush()
    return plan


def demand_for(snapshot: object, requirement_id: str, occurrence: int = 0):
    solver_input = _solver_input(snapshot)
    return solver_input, next(
        demand
        for demand in solver_input.demands
        if demand.requirement_id == requirement_id and demand.occurrence == occurrence
    )


def test_manual_and_locked_preserves_entire_manually_edited_occurrence(
    preservation_context: dict[str, object],
) -> None:
    context = preservation_context
    db = context["db"]
    version = make_base_version(
        context,
        manual_fields=["day", "teacher_id", "room_id"],
        teacher_index=2,
    )
    plan = make_plan(context, version, preservation_mode="manual_and_locked")

    snapshot = create_snapshot(db, plan)
    solver_input, demand = demand_for(snapshot, context["requirements"][0].id)

    assert demand.locked_slot_index is not None
    assert demand.allowed_slot_indexes == (demand.locked_slot_index,)
    assert solver_input.slots[demand.locked_slot_index].period_id == context["periods"][0].id
    assert demand.candidate_teacher_ids == (context["teachers"][2].id,)
    assert demand.candidate_room_ids == (context["rooms"][2].id,)
    unmarked = next(
        item
        for item in solver_input.demands
        if item.requirement_id == context["requirements"][1].id
    )
    assert unmarked.locked_slot_index is None
    assert set(unmarked.candidate_teacher_ids) == {teacher.id for teacher in context["teachers"]}
    assert set(unmarked.candidate_room_ids) == {room.id for room in context["rooms"]}


def test_locked_only_keeps_locked_slot_and_resources(
    preservation_context: dict[str, object],
) -> None:
    context = preservation_context
    version = make_base_version(context, locked=True, teacher_index=2)
    plan = make_plan(context, version, preservation_mode="locked_only")

    solver_input, demand = demand_for(
        create_snapshot(context["db"], plan), context["requirements"][0].id
    )

    assert demand.locked_slot_index is not None
    assert demand.allowed_slot_indexes == (demand.locked_slot_index,)
    assert demand.candidate_teacher_ids == (context["teachers"][2].id,)
    assert demand.candidate_room_ids == (context["rooms"][2].id,)
    assert solver_input.slots[demand.locked_slot_index].period_id == context["periods"][0].id


def test_none_ignores_in_scope_locks_but_keeps_local_scope_outside_fixed(
    preservation_context: dict[str, object],
) -> None:
    context = preservation_context
    db = context["db"]
    version = make_base_version(context, locked=True, teacher_index=2)
    outside_requirement = context["requirements"][1]
    db.add(
        ScheduleEntry(
            school_id=context["school"].id,
            version_id=version.id,
            requirement_id=outside_requirement.id,
            occurrence=0,
            day=1,
            period_id=context["periods"][1].id,
            teacher_id=context["teachers"][0].id,
            target_type=outside_requirement.target_type,
            target_id=outside_requirement.target_id,
            room_id=context["rooms"][0].id,
            duration=1,
            locked=False,
            notes={},
        )
    )
    db.flush()
    plan = make_plan(
        context,
        version,
        preservation_mode="none",
        scope={"type": "local", "scope": "teacher", "object_id": context["teachers"][2].id},
    )

    solver_input, moved = demand_for(create_snapshot(db, plan), context["requirements"][0].id)
    assert moved.locked_slot_index is None
    assert len(moved.allowed_slot_indexes) > 1
    assert set(moved.candidate_teacher_ids) == {teacher.id for teacher in context["teachers"]}
    assert set(moved.candidate_room_ids) == {room.id for room in context["rooms"]}

    outside = next(
        item for item in solver_input.demands if item.requirement_id == outside_requirement.id
    )
    assert outside.locked_slot_index is not None
    assert outside.allowed_slot_indexes == (outside.locked_slot_index,)
    assert outside.candidate_teacher_ids == (context["teachers"][0].id,)
    assert outside.candidate_room_ids == (context["rooms"][0].id,)


def test_local_replan_inherits_base_snapshot_requirement_scope(
    preservation_context: dict[str, object],
) -> None:
    context = preservation_context
    db = context["db"]
    included, outside = context["requirements"]
    source_plan = SchedulePlan(
        school_id=context["school"].id,
        term_id=context["term"].id,
        name="基础范围",
        scope={"type": "grade", "grades": ["高一"]},
        profile="balanced",
        created_by=context["user"].id,
    )
    db.add(source_plan)
    db.flush()
    source_snapshot = ScheduleSnapshot(
        school_id=context["school"].id,
        plan_id=source_plan.id,
        term_id=context["term"].id,
        data_version=1,
        rule_version=1,
        input_hash="base-snapshot-test",
        payload={"requirements": [{"id": included.id}]},
    )
    db.add(source_snapshot)
    db.flush()
    version = make_base_version(context)
    version.snapshot_id = source_snapshot.id
    db.flush()
    plan = make_plan(
        context,
        version,
        preservation_mode="manual_and_locked",
        scope={
            "type": "local",
            "scope": "class",
            "object_id": included.target_id,
            "grades": [],
        },
    )

    snapshot = create_snapshot(db, plan)

    assert [item["id"] for item in snapshot.payload["requirements"]] == [included.id]
    assert outside.id not in {item["id"] for item in snapshot.payload["requirements"]}


def test_stale_base_revision_is_rejected(preservation_context: dict[str, object]) -> None:
    context = preservation_context
    version = make_base_version(context)
    plan = make_plan(
        context,
        version,
        preservation_mode="none",
        base_revision=version.revision + 1,
    )

    with pytest.raises(DomainError) as error:
        create_snapshot(context["db"], plan)

    assert error.value.code == "schedule.base_revision_conflict"
    assert error.value.status == 409


def test_legacy_none_mode_keeps_existing_locked_and_soft_preference_behavior(
    preservation_context: dict[str, object],
) -> None:
    context = preservation_context
    version = make_base_version(context, locked=False)
    plan = make_plan(context, version, preservation_mode=None)

    _, demand = demand_for(create_snapshot(context["db"], plan), context["requirements"][0].id)

    assert demand.locked_slot_index is None
    assert demand.preferred_slot_index is not None
    assert set(demand.candidate_teacher_ids) == {teacher.id for teacher in context["teachers"]}


def test_notes_keep_provenance_and_only_matching_manual_markers() -> None:
    base_entry = SimpleNamespace(
        day=0,
        period_id="period-a",
        teacher_id="teacher-a",
        room_id="room-a",
        notes={
            "manual_fields": ["day", "period_id", "teacher_id", "room_id"],
            "command_id": "cmd-1",
        },
    )

    notes = inherited_schedule_notes(
        base_entry,
        day=1,
        period_id="period-a",
        teacher_id="teacher-b",
        room_id="room-a",
    )

    assert notes == {"manual_fields": ["period_id", "room_id"], "command_id": "cmd-1"}
    assert base_entry.notes["manual_fields"] == ["day", "period_id", "teacher_id", "room_id"]
