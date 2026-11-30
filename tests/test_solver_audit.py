from __future__ import annotations

import itertools
import random
from dataclasses import replace
from types import SimpleNamespace

from backend.modules.academic.domain import Slot
from backend.modules.rules.domain import RuleDefinition
from backend.modules.scheduling.domain import ScheduledSession, SessionDemand
from backend.services.scheduling import _solver_input
from backend.solver.cp_sat import CpSatSolver
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator


def demand(name: str, **kwargs: object) -> SessionDemand:
    return replace(
        SessionDemand(
            name,
            name,
            0,
            "t" + name,
            "admin_class",
            "c" + name,
            frozenset(),
            None,
            None,
            1,
            None,
            (0, 1),
        ),
        **kwargs,
    )


def test_weekly_periods_are_not_occurrences() -> None:
    payload = {
        "term": {"teaching_days": [0]},
        "periods": [{"id": "p1", "sequence": 1}, {"id": "p2", "sequence": 2}],
        "requirements": [
            {
                "id": "r",
                "weekly_lessons": 4,
                "duration": 2,
                "teacher_id": "t",
                "target_type": "admin_class",
                "target_id": "c",
                "room_id": None,
                "student_ids": [],
                "walking_group_id": None,
                "allowed_slots": ["0:1", "0:2"],
                "locked_slots": [],
            }
        ],
        "rules": [],
    }
    result = _solver_input(SimpleNamespace(payload=payload))
    assert len(result.demands) == 2
    assert sum(d.duration for d in result.demands) == 4


def test_unknown_is_not_infeasible_and_validator_checks_boundaries() -> None:
    slots = (Slot(0, "p1", 1, can_chain_next=False), Slot(0, "p2", 2))
    assert CpSatSolver().solve(SolverInput(slots, (demand("a"),), (), 0)).status == "unknown"
    errors = ScheduleValidator().validate([ScheduledSession(demand("a", duration=2), 0)], slots)
    assert any(e.code == "session.boundary" for e in errors)
    errors = ScheduleValidator().validate_solution(SolverInput(slots, (demand("a"),), ()), [])
    assert any(e.code == "requirement.coverage" for e in errors)


def test_precedence_uses_chronology_and_end_time() -> None:
    slots = (Slot(1, "tuesday", 1), Slot(0, "monday", 1))
    rule = RuleDefinition(
        "r",
        "precedence",
        1,
        {"type": "all"},
        "hard",
        3,
        {"before_requirement_id": "a", "after_requirement_id": "b"},
    )
    problem = SolverInput(slots, (demand("a"), demand("b")), (rule,), 2)
    solution = CpSatSolver().solve(problem)
    assert solution.complete
    assert {s.demand.id: s.slot_index for s in solution.sessions} == {"a": 1, "b": 0}
    assert not ScheduleValidator().validate_solution(problem, solution.sessions)


def test_candidate_resources_are_chosen_jointly() -> None:
    slots = (Slot(0, "p", 1),)
    a = demand(
        "a",
        allowed_slot_indexes=(0,),
        teacher_id="busy",
        candidate_teacher_ids=("busy", "free"),
        room_id="r1",
        candidate_room_ids=("r1", "r2"),
        resource_unavailable=(("teacher", "busy", (0,)),),
    )
    b = demand("b", allowed_slot_indexes=(0,), teacher_id="other", room_id="r1")
    problem = SolverInput(slots, (a, b), (), 2)
    solution = CpSatSolver().solve(problem)
    assert solution.complete
    first = next(s for s in solution.sessions if s.demand.id == "a")
    assert first.demand.teacher_id == "free"
    assert first.demand.room_id == "r2"
    assert not ScheduleValidator().validate_solution(problem, solution.sessions)


def test_1000_random_instances_against_independent_exhaustive_oracle() -> None:
    rng = random.Random(20260921)
    slots = (Slot(0, "p1", 1), Slot(0, "p2", 2), Slot(1, "p1", 1))
    for case in range(1000):
        demands = tuple(
            demand(
                str(i),
                teacher_id=f"t{rng.randrange(2)}",
                target_id=f"c{rng.randrange(3)}",
                room_id=f"r{rng.randrange(3)}",
                student_ids=frozenset({f"s{rng.randrange(3)}"}),
                allowed_slot_indexes=tuple(j for j in range(3) if rng.random() < 0.8),
            )
            for i in range(rng.randint(1, 4))
        )
        feasible = False
        for assignment in itertools.product(*(d.allowed_slot_indexes for d in demands)):
            valid = True
            for i, a in enumerate(demands):
                for j, b in enumerate(demands[:i]):
                    shares = (
                        a.teacher_id == b.teacher_id
                        or a.target_id == b.target_id
                        or a.room_id == b.room_id
                        or bool(a.student_ids & b.student_ids)
                    )
                    if shares and assignment[i] == assignment[j]:
                        valid = False
            if valid:
                feasible = True
                break
        problem = SolverInput(slots, demands, (), 2, random_seed=case, num_workers=1)
        solution = CpSatSolver().solve(problem)
        assert solution.complete == feasible, (case, solution.status)
        if feasible:
            assert not ScheduleValidator().validate_solution(problem, solution.sessions), case
