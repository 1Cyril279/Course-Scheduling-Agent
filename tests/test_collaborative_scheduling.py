from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.infrastructure.database import Base
from backend.infrastructure.models import (
    ScheduleEntry,
    SchedulePlan,
    ScheduleVersion,
    School,
    Teacher,
    Term,
    User,
)
from backend.services.scheduling import _solver_input, create_snapshot
from backend.services.seed import seed_development_data
from backend.services.soft_strategy import decide_strategy
from backend.services.timetable import (
    apply_command,
    preview_move,
    publish_version,
    validate_version,
)
from backend.shared.errors import DomainError
from backend.solver.cp_sat import CpSatSolver


@pytest.fixture
def timetable():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        seed_development_data(db)
        school = db.scalar(select(School))
        term = db.scalar(select(Term))
        actor = db.scalar(select(User).where(User.role == "system_admin"))
        plan = SchedulePlan(
            school_id=school.id,
            term_id=term.id,
            name="隔离协同验收",
            scope={"type": "all"},
            created_by=actor.id,
        )
        db.add(plan)
        db.flush()
        snapshot = create_snapshot(db, plan)
        problem = replace(_solver_input(snapshot), time_limit_seconds=5)
        solution = CpSatSolver().solve(problem)
        assert solution.complete
        version = ScheduleVersion(
            school_id=school.id,
            term_id=term.id,
            snapshot_id=snapshot.id,
            name="协同草稿",
            state="draft",
            created_by=actor.id,
            effective_from=term.starts_on,
            effective_to=term.ends_on,
        )
        db.add(version)
        db.flush()
        for session in solution.sessions:
            demand, slot = session.demand, problem.slots[session.slot_index]
            db.add(
                ScheduleEntry(
                    school_id=school.id,
                    version_id=version.id,
                    requirement_id=demand.requirement_id,
                    occurrence=demand.occurrence,
                    day=slot.day,
                    period_id=slot.period_id,
                    teacher_id=demand.teacher_id,
                    target_type=demand.target_type,
                    target_id=demand.target_id,
                    room_id=demand.room_id,
                    duration=demand.duration,
                )
            )
        db.flush()
        assert validate_version(db, school.id, version.id)["valid"]
        yield db, version, actor, term
    engine.dispose()


def command(db, version, actor, kind, payload, **kwargs):
    return apply_command(
        db,
        school_id=version.school_id,
        version_id=version.id,
        actor_id=actor.id,
        command_type=kind,
        expected_revision=version.revision,
        payload=payload,
        idempotency_key=str(uuid4()),
        **kwargs,
    )


def test_conflict_draft_remains_editable_red_evidence_and_undo_restores_provenance(timetable):
    db, version, actor, term = timetable
    entries = list(db.scalars(select(ScheduleEntry).where(ScheduleEntry.version_id == version.id)))
    left = entries[0]
    right = next(
        entry for entry in entries if entry.id != left.id and entry.teacher_id == left.teacher_id
    )
    payload = {"entry_id": left.id, "day": right.day, "period_id": right.period_id}
    assert preview_move(db, version.school_id, version.id, **payload)["level"] == "hard"
    with pytest.raises(DomainError, match="移动会产生硬冲突"):
        command(db, version, actor, "MoveSession", payload)
    _, applied = command(db, version, actor, "MoveSession", payload, allow_conflicting_draft=True)
    report = validate_version(db, version.school_id, version.id)
    assert version.state == "incomplete_draft" and report["hard_conflicts"] > 0
    assert {"day", "period_id"} <= set(left.notes["manual_fields"])
    assert any(
        {"type": "schedule_entry", "id": left.id} in issue["related_entities"]
        for issue in report["issues"]
    )
    with pytest.raises(DomainError) as rejected:
        publish_version(
            db,
            school_id=version.school_id,
            version_id=version.id,
            actor_id=actor.id,
            name=version.name,
            effective_from=term.starts_on,
            effective_to=term.ends_on,
            expected_revision=version.revision,
        )
    assert rejected.value.code == "schedule.validation_failed"
    command(db, version, actor, "Undo", {"command_id": applied.id})
    assert validate_version(db, version.school_id, version.id)["hard_conflicts"] == 0
    assert left.notes.get("manual_fields", []) == []
    assert version.state == "draft"


def test_conflict_opt_in_cannot_move_locked_entry_or_use_invalid_day(timetable):
    db, version, actor, _ = timetable
    entry = db.scalar(select(ScheduleEntry).where(ScheduleEntry.version_id == version.id))
    command(db, version, actor, "LockSession", {"entry_id": entry.id})
    with pytest.raises(DomainError):
        command(
            db,
            version,
            actor,
            "MoveSession",
            {"entry_id": entry.id, "day": entry.day, "period_id": entry.period_id},
            allow_conflicting_draft=True,
        )
    with pytest.raises(DomainError) as error:
        command(
            db,
            version,
            actor,
            "MoveSession",
            {"entry_id": entry.id, "day": 6, "period_id": entry.period_id},
            allow_conflicting_draft=True,
        )
    assert error.value.code == "schedule.day_invalid"


def test_soft_strategy_acceptance_is_version_bound_and_manual_is_not_acceptance(timetable):
    db, version, actor, term = timetable
    entry = db.scalar(select(ScheduleEntry).where(ScheduleEntry.version_id == version.id))
    teacher = db.get(Teacher, entry.teacher_id)
    teacher.preferred_slots = ["0:999"]
    report = validate_version(db, version.school_id, version.id)
    assert report["soft_violations"] > 0 and report["strategy_review"]["status"] == "pending"
    assert any(issue["code"] == "teacher.preferred_slot" for issue in report["issues"])
    with pytest.raises(DomainError) as missing:
        publish_version(
            db,
            school_id=version.school_id,
            version_id=version.id,
            actor_id=actor.id,
            name=version.name,
            effective_from=term.starts_on,
            effective_to=term.ends_on,
            expected_revision=version.revision,
        )
    assert missing.value.code == "schedule.strategy_required"
    review = version.strategy_review
    decide_strategy(
        version,
        expected_revision=version.revision,
        validation_digest=review["validation_digest"],
        decision="manual",
        actor_id=actor.id,
    )
    assert (
        validate_version(db, version.school_id, version.id)["strategy_review"]["status"] == "manual"
    )
    decide_strategy(
        version,
        expected_revision=version.revision,
        validation_digest=review["validation_digest"],
        decision="accept",
        actor_id=actor.id,
    )
    assert (
        validate_version(db, version.school_id, version.id)["strategy_review"]["status"]
        == "accepted"
    )
    old_digest = version.strategy_review["validation_digest"]
    entry.day = (entry.day + 1) % 5
    report = validate_version(db, version.school_id, version.id)
    assert report["strategy_review"]["status"] == "pending"
    with pytest.raises(DomainError) as stale:
        decide_strategy(
            version,
            expected_revision=version.revision,
            validation_digest=old_digest,
            decision="accept",
            actor_id=actor.id,
        )
    assert stale.value.code == "schedule.strategy_stale"


def test_teacher_limits_are_checked_in_workbench(timetable):
    db, version, _, _ = timetable
    teacher = db.scalar(select(Teacher))
    teacher.weekly_capacity = 0
    teacher.max_daily_periods = 0
    teacher.max_consecutive_periods = 0
    report = validate_version(db, version.school_id, version.id)
    codes = {issue["code"] for issue in report["issues"]}
    assert {"teacher.capacity", "teacher.daily_maximum", "teacher.consecutive_maximum"} <= codes
