from __future__ import annotations

from dataclasses import replace

from backend.modules.academic.domain import Slot
from backend.modules.rules.domain import RuleDefinition
from backend.modules.scheduling.domain import ScheduledSession, SessionDemand
from backend.services.scheduling import dominant_tier_weights
from backend.solver.cp_sat import CpSatSolver
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator


def demand(
    demand_id: str,
    *,
    teacher: str,
    target: str,
    allowed: tuple[int, ...] = (0, 1),
    walking_group: str | None = None,
) -> SessionDemand:
    return SessionDemand(
        id=demand_id,
        requirement_id=f"requirement-{demand_id}",
        occurrence=0,
        teacher_id=teacher,
        target_type="admin_class",
        target_id=target,
        student_ids=frozenset(),
        room_id=None,
        room_type=None,
        duration=1,
        walking_group_id=walking_group,
        allowed_slot_indexes=allowed,
    )


def test_solver_avoids_teacher_double_booking() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    first = demand("a", teacher="teacher-1", target="class-1")
    second = demand("b", teacher="teacher-1", target="class-2")
    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(first, second), rules=()))

    assert solution.complete
    assert {session.slot_index for session in solution.sessions} == {0, 1}
    assert ScheduleValidator().validate(solution.sessions, slots) == []


def test_identical_weekly_occurrences_use_canonical_slot_order() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    first = replace(
        demand("a", teacher="teacher-1", target="class-1"),
        requirement_id="shared-requirement",
        occurrence=0,
    )
    second = replace(
        demand("b", teacher="teacher-1", target="class-1"),
        requirement_id="shared-requirement",
        occurrence=1,
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(second, first), rules=()))

    assert solution.complete
    assert {item.demand.id: item.slot_index for item in solution.sessions} == {"a": 0, "b": 1}


def test_solver_keeps_walking_group_synchronized() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    first = demand("a", teacher="teacher-1", target="class-1", walking_group="walking-1")
    second = demand("b", teacher="teacher-2", target="class-2", walking_group="walking-1")
    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(first, second), rules=()))

    assert solution.complete
    assert len({session.slot_index for session in solution.sessions}) == 1


def test_independent_validator_detects_student_collision() -> None:
    slots = (Slot(day=0, period_id="p1", sequence=1),)
    common = frozenset({"student-1"})
    left = demand("a", teacher="teacher-1", target="class-1", allowed=(0,))
    right = demand("b", teacher="teacher-2", target="class-2", allowed=(0,))
    left = replace(left, student_ids=common)
    right = replace(right, student_ids=common)

    conflicts = ScheduleValidator().validate(
        [
            ScheduledSession(demand=left, slot_index=0),
            ScheduledSession(demand=right, slot_index=0),
        ],
        slots,
    )

    assert any(conflict.code == "student.double_booking" for conflict in conflicts)


def test_soft_rule_can_be_violated_and_changes_score() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p5", sequence=5),
    )
    session_demand = replace(
        demand("soft", teacher="teacher-1", target="class-1"),
        locked_slot_index=1,
        rule_ids=frozenset({"morning"}),
    )
    rule = RuleDefinition(
        id="morning",
        rule_type="morning_preference",
        schema_version=1,
        scope={"type": "all"},
        hardness="soft",
        weight_level=5,
        parameters={},
    )

    solution = CpSatSolver().solve(
        SolverInput(slots=slots, demands=(session_demand,), rules=(rule,))
    )

    assert solution.complete
    assert solution.sessions[0].slot_index == 1
    assert solution.score < 100


def test_slot_preference_soft_rule_penalizes_nonpreferred_start() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    session_demand = replace(
        demand("slot-pref", teacher="teacher-1", target="class-1"),
        rule_ids=frozenset({"slot-pref-rule"}),
    )
    rule = RuleDefinition(
        id="slot-pref-rule",
        rule_type="slot_preference",
        schema_version=1,
        scope={"type": "all"},
        hardness="soft",
        weight_level=5,
        parameters={"slots": ["0:2"]},
    )

    solution = CpSatSolver().solve(
        SolverInput(slots=slots, demands=(session_demand,), rules=(rule,))
    )

    assert solution.complete
    assert solution.sessions[0].slot_index == 1


def test_first_feasible_mode_can_skip_soft_objective_layers() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    session_demand = replace(
        demand("feasibility-only", teacher="teacher-1", target="class-1"),
        rule_ids=frozenset({"slot-pref-rule"}),
    )
    rule = RuleDefinition(
        id="slot-pref-rule",
        rule_type="slot_preference",
        schema_version=1,
        scope={"type": "all"},
        hardness="soft",
        weight_level=5,
        parameters={"slots": ["0:2"]},
    )

    solution = CpSatSolver(
        stop_after_first_feasible=True,
        clear_objective_for_first_feasible=True,
    ).solve(SolverInput(slots=slots, demands=(session_demand,), rules=(rule,)))

    assert solution.complete
    assert solution.status == "feasible"
    assert solution.metrics["objective_cleared_for_feasibility"] is True
    assert [layer["name"] for layer in solution.metrics["layers"]] == ["feasibility"]
    assert solution.metrics["layers"][0]["optimal"] is False


def test_independent_validator_rejects_duration_overrun() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    session_demand = replace(
        demand("duration", teacher="teacher-1", target="class-1"),
        duration=2,
        allowed_slot_indexes=(1,),
    )

    conflicts = ScheduleValidator().validate(
        [ScheduledSession(demand=session_demand, slot_index=1)],
        slots,
    )

    assert any(conflict.code == "session.duration_overrun" for conflict in conflicts)


def test_hard_preserve_base_rule_uses_preferred_slot() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    session_demand = replace(
        demand("preserve", teacher="teacher-1", target="class-1"),
        preferred_slot_index=1,
        rule_ids=frozenset({"preserve-rule"}),
    )
    rule = RuleDefinition(
        id="preserve-rule",
        rule_type="preserve_base_schedule",
        schema_version=1,
        scope={"type": "all"},
        hardness="hard",
        weight_level=5,
        parameters={},
    )

    solution = CpSatSolver().solve(
        SolverInput(slots=slots, demands=(session_demand,), rules=(rule,))
    )

    assert solution.complete
    assert solution.sessions[0].slot_index == 1


def test_not_simultaneous_rule_checks_all_duration_periods() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
        Slot(day=0, period_id="p3", sequence=3),
    )
    left = replace(
        demand("left", teacher="teacher-1", target="class-1", allowed=(0,)),
        duration=2,
    )
    right = demand(
        "right",
        teacher="teacher-2",
        target="class-2",
        allowed=(1, 2),
    )
    rule = RuleDefinition(
        id="separate",
        rule_type="not_simultaneous",
        schema_version=1,
        scope={"type": "all"},
        hardness="hard",
        weight_level=5,
        parameters={
            "requirement_ids": [
                left.requirement_id,
                right.requirement_id,
            ]
        },
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(left, right), rules=(rule,)))

    assert solution.complete
    assert next(item.slot_index for item in solution.sessions if item.demand.id == right.id) == 2


def test_fixed_and_simultaneous_hard_rules() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(day=0, period_id="p2", sequence=2),
    )
    left = replace(
        demand("fixed-left", teacher="teacher-1", target="class-1"),
        rule_ids=frozenset({"fixed", "same-time"}),
    )
    right = replace(
        demand("fixed-right", teacher="teacher-2", target="class-2"),
        rule_ids=frozenset({"same-time"}),
    )
    rules = (
        RuleDefinition(
            id="fixed",
            rule_type="fixed_time",
            schema_version=1,
            scope={"type": "all"},
            hardness="hard",
            weight_level=5,
            parameters={"slot": "0:2"},
        ),
        RuleDefinition(
            id="same-time",
            rule_type="simultaneous",
            schema_version=1,
            scope={"type": "all"},
            hardness="hard",
            weight_level=5,
            parameters={
                "requirement_ids": [
                    left.requirement_id,
                    right.requirement_id,
                ]
            },
        ),
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(left, right), rules=rules))

    assert solution.complete
    assert {item.slot_index for item in solution.sessions} == {1}


def test_distribution_daily_maximum_and_consecutive_rules() -> None:
    slots = (
        Slot(day=0, period_id="d0p1", sequence=1),
        Slot(day=0, period_id="d0p2", sequence=2),
        Slot(day=1, period_id="d1p1", sequence=1),
        Slot(day=1, period_id="d1p2", sequence=2),
    )
    first = demand("spread-1", teacher="teacher-1", target="class-1", allowed=(0, 1, 2, 3))
    second = replace(
        demand("spread-2", teacher="teacher-1", target="class-1", allowed=(0, 1, 2, 3)),
        requirement_id=first.requirement_id,
        occurrence=1,
    )
    rules = tuple(
        RuleDefinition(
            id=rule_type,
            rule_type=rule_type,
            schema_version=1,
            scope={"requirement_ids": [first.requirement_id]},
            hardness="hard",
            weight_level=5,
            parameters=parameters,
        )
        for rule_type, parameters in (
            ("daily_maximum", {"maximum": 1}),
            ("minimum_distribution", {"days": 2}),
        )
    )
    distributed = CpSatSolver().solve(
        SolverInput(slots=slots, demands=(first, second), rules=rules)
    )
    assert distributed.complete
    assert {slots[item.slot_index].day for item in distributed.sessions} == {0, 1}

    consecutive_rule = RuleDefinition(
        id="consecutive",
        rule_type="consecutive",
        schema_version=1,
        scope={"requirement_ids": [first.requirement_id]},
        hardness="hard",
        weight_level=5,
        parameters={"duration": 2},
    )
    consecutive = CpSatSolver().solve(
        SolverInput(
            slots=slots,
            demands=(first, second),
            rules=(consecutive_rule,),
        )
    )
    assert consecutive.complete
    ordered = sorted(item.slot_index for item in consecutive.sessions)
    assert slots[ordered[0]].day == slots[ordered[1]].day
    assert slots[ordered[1]].sequence == slots[ordered[0]].sequence + 1


def test_precedence_continuity_and_compactness_hard_rules() -> None:
    slots = tuple(
        Slot(day=0, period_id=f"p{sequence}", sequence=sequence) for sequence in range(1, 5)
    )
    before = demand("before", teacher="teacher-1", target="class-1", allowed=(0, 1, 2, 3))
    after = demand("after", teacher="teacher-2", target="class-2", allowed=(0, 1, 2, 3))
    precedence = RuleDefinition(
        id="precedence",
        rule_type="precedence",
        schema_version=1,
        scope={"type": "all"},
        hardness="hard",
        weight_level=5,
        parameters={
            "before_requirement_id": before.requirement_id,
            "after_requirement_id": after.requirement_id,
        },
    )
    ordered = CpSatSolver().solve(
        SolverInput(slots=slots, demands=(before, after), rules=(precedence,))
    )
    positions = {item.demand.id: item.slot_index for item in ordered.sessions}
    assert ordered.complete
    assert positions["before"] < positions["after"]

    same_teacher_left = demand(
        "continuity-left",
        teacher="teacher-3",
        target="class-3",
        allowed=(0, 1, 2),
    )
    same_teacher_right = demand(
        "continuity-right",
        teacher="teacher-3",
        target="class-4",
        allowed=(0, 1, 2),
    )
    continuity = RuleDefinition(
        id="continuity",
        rule_type="teacher_continuity",
        schema_version=1,
        scope={"teacher_ids": ["teacher-3"]},
        hardness="hard",
        weight_level=5,
        parameters={"maximum": 1},
    )
    separated = CpSatSolver().solve(
        SolverInput(
            slots=slots,
            demands=(same_teacher_left, same_teacher_right),
            rules=(continuity,),
        )
    )
    assert separated.complete
    assert abs(separated.sessions[0].slot_index - separated.sessions[1].slot_index) > 1

    locked_left = replace(same_teacher_left, locked_slot_index=0, allowed_slot_indexes=(0,))
    locked_right = replace(same_teacher_right, locked_slot_index=3, allowed_slot_indexes=(3,))
    compactness = RuleDefinition(
        id="compactness",
        rule_type="teacher_compactness",
        schema_version=1,
        scope={"teacher_ids": ["teacher-3"]},
        hardness="hard",
        weight_level=5,
        parameters={},
    )
    compact = CpSatSolver().solve(
        SolverInput(
            slots=slots,
            demands=(locked_left, locked_right),
            rules=(compactness,),
        )
    )
    assert not compact.complete


def test_soft_rule_weight_changes_penalty() -> None:
    slots = (Slot(day=0, period_id="p5", sequence=5),)
    session_demand = replace(
        demand(
            "weighted",
            teacher="teacher-1",
            target="class-1",
            allowed=(0,),
        ),
        locked_slot_index=0,
        rule_ids=frozenset({"morning"}),
    )

    def score(weight: int) -> int:
        rule = RuleDefinition(
            id="morning",
            rule_type="morning_preference",
            schema_version=1,
            scope={"type": "all"},
            hardness="soft",
            weight_level=weight,
            parameters={},
        )
        return (
            CpSatSolver()
            .solve(SolverInput(slots=slots, demands=(session_demand,), rules=(rule,)))
            .score
        )

    assert score(5) < score(1)


def test_weekend_block_demands_only_start_on_declared_pair_boundary() -> None:
    slots = (
        Slot(
            day=5,
            period_id="w1",
            sequence=1,
            profile_key="weekend",
            start_mode="block_only",
            can_chain_next=True,
        ),
        Slot(
            day=5,
            period_id="w2",
            sequence=2,
            profile_key="weekend",
            start_mode="continuation",
            can_chain_next=False,
        ),
        Slot(
            day=5,
            period_id="w3",
            sequence=3,
            profile_key="weekend",
            start_mode="block_only",
            can_chain_next=True,
        ),
        Slot(
            day=5,
            period_id="w4",
            sequence=4,
            profile_key="weekend",
            start_mode="continuation",
            can_chain_next=False,
        ),
    )
    block = replace(
        demand(
            "weekend-block",
            teacher="teacher-1",
            target="class-1",
            allowed=(0, 1, 2, 3),
        ),
        duration=2,
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(block,), rules=()))

    assert solution.complete
    assert solution.sessions[0].slot_index in {0, 2}


def test_higher_importance_course_wins_competing_time_preference() -> None:
    slots = (
        Slot(
            day=0,
            period_id="p1",
            sequence=1,
            time_band_ids=frozenset({"garbage"}),
        ),
        Slot(day=0, period_id="p2", sequence=2),
    )
    high = replace(
        demand("high", teacher="teacher-high", target="same-class"),
        importance_weight=100,
        time_preferences=(("garbage", "avoid", 5),),
    )
    low = replace(
        demand("low", teacher="teacher-low", target="same-class"),
        importance_weight=1,
        time_preferences=(("garbage", "preferred", 5),),
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(high, low), rules=()))

    assert solution.complete
    positions = {scheduled.demand.id: scheduled.slot_index for scheduled in solution.sessions}
    assert positions == {"high": 1, "low": 0}


def test_forbidden_band_blocks_every_period_covered_by_a_long_session() -> None:
    slots = (
        Slot(day=0, period_id="p1", sequence=1),
        Slot(
            day=0,
            period_id="p2",
            sequence=2,
            time_band_ids=frozenset({"forbidden-band"}),
        ),
        Slot(day=0, period_id="p3", sequence=3),
        Slot(day=0, period_id="p4", sequence=4),
    )
    block = replace(
        demand(
            "forbidden-coverage",
            teacher="teacher-1",
            target="class-1",
            allowed=(0, 1, 2, 3),
        ),
        duration=2,
        time_preferences=(("forbidden-band", "forbidden", 5),),
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=(block,), rules=()))

    assert solution.complete
    assert solution.sessions[0].slot_index == 2


def test_tier_weights_dominate_all_lower_tier_preference_budget() -> None:
    tiers = [
        {"code": "A", "rank": 1, "weight": 8},
        {"code": "B", "rank": 2, "weight": 4},
        {"code": "C", "rank": 3, "weight": 2},
        {"code": "D", "rank": 4, "weight": 1},
    ]
    loads = {"A": 5, "B": 8, "C": 12, "D": 20}

    weights = dominant_tier_weights(tiers, loads)

    assert weights["C"] > loads["D"] * 5 * weights["D"]
    assert weights["B"] > (loads["C"] * 5 * weights["C"] + loads["D"] * 5 * weights["D"])
    assert weights["A"] > (
        loads["B"] * 5 * weights["B"]
        + loads["C"] * 5 * weights["C"]
        + loads["D"] * 5 * weights["D"]
    )


def test_solver_accepts_seven_days_with_thirty_two_slots_each() -> None:
    slots = tuple(
        Slot(
            day=day,
            period_id=f"day-{day}-period-{sequence}",
            sequence=sequence,
            profile_key=f"profile-{day}",
        )
        for day in range(7)
        for sequence in range(1, 33)
    )
    demands = tuple(
        demand(
            f"scale-{index}",
            teacher=f"teacher-{index}",
            target=f"class-{index}",
            allowed=tuple(range(len(slots))),
        )
        for index in range(64)
    )

    solution = CpSatSolver().solve(SolverInput(slots=slots, demands=demands, rules=()))

    assert solution.complete
    assert len(solution.sessions) == 64
    assert solution.metrics["wall_time"] < 5


def test_diagnosis_proves_fixed_room_collision_and_respects_alternatives() -> None:
    slots = (Slot(day=0, period_id="p1", sequence=1),)
    first = replace(demand("a", teacher="t1", target="c1", allowed=(0,)), room_id="r1")
    second = replace(demand("b", teacher="t2", target="c2", allowed=(0,)), room_id="r1")
    problem = SolverInput(slots=slots, demands=(first, second), rules=())
    result = CpSatSolver().solve(problem)
    assert result.status == "infeasible"
    assert result.metrics["diagnosis_status"] == "identified"
    assert result.failures[0].code == "schedule.fixed_resource_collision"
    assert {"type": "room", "id": "r1"} in result.failures[0].related_entities
    candidate = replace(second, candidate_room_ids=("r1", "r2"))
    assert CpSatSolver().solve(replace(problem, demands=(first, candidate))).complete


def test_diagnosis_proves_rule_combination_and_validates_each_preview() -> None:
    slots = (Slot(0, "p1", 1), Slot(0, "p2", 2))
    first = demand("a", teacher="t1", target="c1")
    second = demand("b", teacher="t2", target="c2")
    ids = [first.requirement_id, second.requirement_id]
    rules = tuple(
        RuleDefinition(
            id=kind,
            rule_type=kind,
            schema_version=1,
            scope={"type": "all"},
            hardness="hard",
            weight_level=1,
            parameters={"requirement_ids": ids},
            enabled=True,
        )
        for kind in ("simultaneous", "not_simultaneous")
    )
    result = CpSatSolver().solve(SolverInput(slots=slots, demands=(first, second), rules=rules))
    assert result.status == "infeasible"
    assert result.metrics["diagnosis_status"] == "identified"
    assert result.failures[0].code == "schedule.conflicting_rules"
    assert {row["rule_id"]: row["status"] for row in result.metrics["repair_previews"]} == {
        "simultaneous": "feasible",
        "not_simultaneous": "feasible",
    }


def test_diagnosis_identifies_a_block_without_contiguous_slots() -> None:
    first = replace(demand("a", teacher="t1", target="c1", allowed=(0,)), duration=2)
    problem = SolverInput(slots=(Slot(0, "p1", 1),), demands=(first,), rules=())
    result = CpSatSolver().solve(problem)
    assert result.status == "infeasible"
    assert result.metrics["diagnosis_status"] == "identified"
    assert result.failures[0].related_entities[0]["id"] == first.requirement_id
