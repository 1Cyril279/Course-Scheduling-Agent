from __future__ import annotations

from dataclasses import replace

import pytest

from backend.modules.academic.domain import Slot
from backend.modules.rules.domain import RuleDefinition
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator
from backend.solver.warm_start import compressed_candidate
from tests.test_solver import demand


def problem() -> SolverInput:
    slots = tuple(
        Slot(day=day, period_id=f"p{seq}", sequence=seq) for day in range(3) for seq in range(1, 4)
    )
    first = replace(
        demand("a", teacher="t1", target="c1", allowed=tuple(range(9))),
        requirement_id="r1",
        room_id="room",
        student_ids=frozenset({"student"}),
    )
    second = replace(
        demand("b", teacher="t2", target="c2", allowed=tuple(range(9))),
        requirement_id="r2",
        room_id="room",
        student_ids=frozenset({"student"}),
    )
    return SolverInput(
        slots=slots,
        demands=tuple(replace(first, id=f"a{i}", occurrence=i) for i in range(3))
        + tuple(replace(second, id=f"b{i}", occurrence=i) for i in range(2)),
        rules=(),
        teacher_daily_maximums=(("t1", 1),),
        teacher_consecutive_maximums=(("t2", 1),),
        teacher_capacities=(("t1", 3), ("t2", 2)),
    )


def test_compressed_hint_keeps_resources_occurrences_and_teacher_limits():
    source = problem()
    source = replace(
        source,
        demands=tuple(
            replace(d, resource_unavailable=(("teacher", "t1", (0, 3, 6)),))
            if d.teacher_id == "t1"
            else d
            for d in source.demands
        ),
    )
    candidate = compressed_candidate(source, time_limit_seconds=2)
    assert candidate is not None and candidate.status == "feasible"
    assert len(candidate.sessions) == len(source.demands)
    assert not [
        item
        for item in ScheduleValidator().validate_solution(source, candidate.sessions)
        if item.level == "hard"
    ]
    assert {
        session.slot_index for session in candidate.sessions if session.demand.teacher_id == "t1"
    }
    assert all(
        session.slot_index not in {0, 3, 6}
        for session in candidate.sessions
        if session.demand.teacher_id == "t1"
    )
    assert candidate.metrics["warm_start_variables"] < len(source.demands) * len(source.slots)


@pytest.mark.parametrize(
    "change",
    [
        {"duration": 2},
        {"candidate_room_ids": ("room", "other")},
        {"walking_group_id": "walking"},
        {"locked_slot_index": 0},
        {"allowed_slot_indexes": (0, 1)},
    ],
)
def test_hint_skips_non_interchangeable_or_complex_occurrences(change):
    source = problem()
    source = replace(source, demands=(replace(source.demands[0], **change), *source.demands[1:]))
    assert compressed_candidate(source, time_limit_seconds=2) is None


def test_hint_cannot_bypass_weekly_capacity_custom_rules_or_cancellation():
    source = problem()
    assert (
        compressed_candidate(replace(source, teacher_capacities=(("t1", 2),)), time_limit_seconds=2)
        is None
    )
    rule = RuleDefinition(
        id="fixed",
        rule_type="fixed_time",
        schema_version=1,
        scope={"type": "all"},
        hardness="hard",
        weight_level=1,
        parameters={"slot": "0:1"},
    )
    assert compressed_candidate(replace(source, rules=(rule,)), time_limit_seconds=2) is None
    assert compressed_candidate(source, time_limit_seconds=2, cancelled=lambda: True) is None
    assert compressed_candidate(source, time_limit_seconds=0) is None
