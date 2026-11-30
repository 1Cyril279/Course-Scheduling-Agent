"""Teacher-record constraints: 每日课时上限 / 连续课时上限 / 连堂许可 / 偏好时间.

Every constraint must exist in two independent places (see docs/rule-catalog.md):
the CP-SAT compilation and the post-solve validator. These tests exercise each
one against both, and confirm the model is unchanged when no limits are given.
"""

from __future__ import annotations

from dataclasses import replace

from backend.modules.academic.domain import Slot
from backend.modules.scheduling.domain import ScheduledSession, SessionDemand
from backend.solver.cp_sat import CpSatSolver
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator


def demand(name: str, **kwargs: object) -> SessionDemand:
    return replace(
        SessionDemand(
            name,
            name,
            0,
            "T",
            "admin_class",
            "c" + name,
            frozenset(),
            None,
            None,
            1,
            None,
            (),
        ),
        **kwargs,
    )


def solve(slots: tuple[Slot, ...], demands: tuple[SessionDemand, ...], **kwargs: object):
    problem = SolverInput(slots, demands, (), 5, **kwargs)  # type: ignore[arg-type]
    return problem, CpSatSolver().solve(problem)


def two_days() -> tuple[Slot, ...]:
    return (
        Slot(0, "d0p1", 1),
        Slot(0, "d0p2", 2),
        Slot(1, "d1p1", 1),
        Slot(1, "d1p2", 2),
    )


def one_day_pair() -> tuple[Slot, ...]:
    return (Slot(0, "p1", 1), Slot(0, "p2", 2))


def test_daily_maximum_is_a_hard_limit() -> None:
    slots = two_days()
    demands = tuple(
        demand(name, allowed_slot_indexes=(0, 1, 2, 3)) for name in ("a", "b", "c")
    )
    # Three sessions across two days fit when nothing caps the day.
    _, unconstrained = solve(slots, demands)
    assert unconstrained.complete

    # One session per day cannot hold three sessions.
    _, constrained = solve(slots, demands, teacher_daily_maximums=(("T", 1),))
    assert not constrained.complete
    assert constrained.status == "infeasible"


def test_daily_maximum_allows_a_fitting_schedule() -> None:
    slots = two_days()
    demands = tuple(demand(name, allowed_slot_indexes=(0, 1, 2, 3)) for name in ("a", "b"))
    _, solution = solve(slots, demands, teacher_daily_maximums=(("T", 1),))
    assert solution.complete
    days = {slots[session.slot_index].day for session in solution.sessions}
    assert len(days) == 2


def test_consecutive_maximum_is_a_hard_limit() -> None:
    slots = one_day_pair()
    demands = tuple(demand(name, allowed_slot_indexes=(0, 1)) for name in ("a", "b"))
    _, unconstrained = solve(slots, demands)
    assert unconstrained.complete

    # Two sessions in a two-period day are necessarily adjacent.
    _, constrained = solve(slots, demands, teacher_consecutive_maximums=(("T", 1),))
    assert not constrained.complete


def test_consecutive_maximum_permits_a_gap() -> None:
    slots = (Slot(0, "p1", 1), Slot(0, "p2", 2), Slot(0, "p3", 3))
    demands = tuple(demand(name, allowed_slot_indexes=(0, 1, 2)) for name in ("a", "b"))
    _, solution = solve(slots, demands, teacher_consecutive_maximums=(("T", 1),))
    assert solution.complete
    sequences = sorted(slots[session.slot_index].sequence for session in solution.sessions)
    assert sequences == [1, 3]


def test_double_period_ban_is_a_hard_limit() -> None:
    slots = one_day_pair()
    demands = (demand("a", duration=2, allowed_slot_indexes=(0,)),)
    _, unconstrained = solve(slots, demands)
    assert unconstrained.complete

    _, constrained = solve(slots, demands, teacher_double_period_forbidden=("T",))
    assert not constrained.complete


def test_double_period_ban_does_not_affect_single_periods() -> None:
    slots = one_day_pair()
    demands = (demand("a", allowed_slot_indexes=(0, 1)),)
    _, solution = solve(slots, demands, teacher_double_period_forbidden=("T",))
    assert solution.complete


def test_preferred_slots_is_soft_and_steers_the_result() -> None:
    slots = one_day_pair()
    demands = (demand("a", allowed_slot_indexes=(0, 1)),)
    _, solution = solve(slots, demands, teacher_preferred_slots=(("T", ("0:2",)),))
    assert solution.complete
    assert solution.sessions[0].slot_index == 1


def test_unreachable_preference_never_makes_the_model_infeasible() -> None:
    slots = one_day_pair()
    demands = (demand("a", allowed_slot_indexes=(0,)),)
    _, solution = solve(slots, demands, teacher_preferred_slots=(("T", ("0:99",)),))
    assert solution.complete
    # The validator reports the soft miss rather than hiding it.
    problem = SolverInput(
        slots, demands, (), 5, teacher_preferred_slots=(("T", ("0:2",)),)
    )
    conflicts = ScheduleValidator().validate_solution(problem, solution.sessions)
    assert [item.code for item in conflicts] == ["teacher.preferred_slot"]
    assert conflicts[0].level == "soft"


def test_validator_detects_daily_maximum_without_the_solver() -> None:
    slots = (Slot(0, "p1", 1), Slot(0, "p2", 2), Slot(0, "p3", 3))
    demands = tuple(demand(name, allowed_slot_indexes=(0, 1, 2)) for name in ("a", "b", "c"))
    sessions = [
        ScheduledSession(demands[0], 0),
        ScheduledSession(demands[1], 1),
        ScheduledSession(demands[2], 2),
    ]
    problem = SolverInput(slots, demands, (), 5, teacher_daily_maximums=(("T", 2),))
    conflicts = ScheduleValidator().validate_solution(problem, sessions)
    assert [item.code for item in conflicts] == ["teacher.daily_maximum"]


def test_validator_detects_consecutive_maximum_without_the_solver() -> None:
    slots = one_day_pair()
    demands = tuple(demand(name, allowed_slot_indexes=(0, 1)) for name in ("a", "b"))
    sessions = [ScheduledSession(demands[0], 0), ScheduledSession(demands[1], 1)]
    problem = SolverInput(slots, demands, (), 5, teacher_consecutive_maximums=(("T", 1),))
    conflicts = ScheduleValidator().validate_solution(problem, sessions)
    assert [item.code for item in conflicts] == ["teacher.consecutive_maximum"]


def test_validator_detects_forbidden_double_period_without_the_solver() -> None:
    slots = one_day_pair()
    demands = (demand("a", duration=2, allowed_slot_indexes=(0,)),)
    sessions = [ScheduledSession(demands[0], 0)]
    problem = SolverInput(slots, demands, (), 5, teacher_double_period_forbidden=("T",))
    conflicts = ScheduleValidator().validate_solution(problem, sessions)
    assert [item.code for item in conflicts] == ["teacher.double_period_forbidden"]


def test_no_limits_keeps_the_previous_model() -> None:
    """Unconstrained input must stay feasible and valid, as before this change."""
    slots = two_days()
    demands = tuple(
        demand(name, allowed_slot_indexes=(0, 1, 2, 3)) for name in ("a", "b", "c")
    )
    problem, solution = solve(slots, demands)
    assert solution.complete
    assert not ScheduleValidator().validate_solution(problem, solution.sessions)
