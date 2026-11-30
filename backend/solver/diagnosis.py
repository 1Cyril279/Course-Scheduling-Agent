"""Explain proved infeasibility without changing the production model."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from backend.modules.scheduling.domain import FailureExplanation, ScheduledSession, SessionDemand
from backend.solver.ports import CancelCallback, SolverInput
from backend.solver.validator import ScheduleValidator


def demand_entity(demand: SessionDemand) -> dict[str, Any]:
    return {"type": "requirement", "id": demand.requirement_id, "occurrence": demand.occurrence}


def fixed_conflict(
    problem: SolverInput,
    starts: dict[str, list[int]],
    covered: Callable[[SessionDemand, int], tuple[int, ...]],
) -> FailureExplanation | None:
    occupied: dict[tuple[str, str, int], SessionDemand] = {}
    workload: dict[str, list[SessionDemand]] = defaultdict(list)
    for demand in problem.demands:
        teacher_ids = demand.candidate_teacher_ids or (demand.teacher_id,)
        room_ids = demand.candidate_room_ids or (demand.room_id,)
        if len(teacher_ids) == 1:
            workload[teacher_ids[0]].append(demand)
        candidates = starts.get(demand.id, [])
        if len(candidates) != 1:
            continue
        for kind, resources in (("teacher", teacher_ids), ("room", room_ids)):
            if len(resources) != 1 or not (resource := resources[0]):
                continue
            for slot_index in covered(demand, candidates[0]):
                key = (kind, resource, slot_index)
                other = occupied.get(key)
                if other is None:
                    occupied[key] = demand
                    continue
                slot = problem.slots[slot_index]
                label = "教师" if kind == "teacher" else "教室"
                return FailureExplanation(
                    "schedule.fixed_resource_collision",
                    f"固定课次占用同一{label}",
                    f"两次课都必须使用同一{label}，"
                    f"且同时覆盖星期{slot.day + 1}第{slot.sequence}节。",
                    ("适用于当前排课快照",),
                    ("调整其中一次课的固定时段或资源",),
                    (
                        demand_entity(other),
                        demand_entity(demand),
                        {"type": kind, "id": resource},
                        {"type": "period", "id": slot.period_id, "day": slot.day},
                        *(
                            source
                            for item in (other, demand)
                            for source in item.diagnostic_sources
                            if "slot" in source
                        ),
                    ),
                )
    for teacher_id, capacity in problem.teacher_capacities:
        demands = workload.get(teacher_id, [])
        periods = sum(d.duration for d in demands)
        if periods > capacity:
            return FailureExplanation(
                "schedule.teacher_capacity",
                "教师周课时超过硬上限",
                f"固定分给该教师的课程共 {periods} 节，周上限为 {capacity} 节。",
                ("按课时计数，包含连堂覆盖的全部节次",),
                ("调整任课分配或核对教师周上限",),
                ({"type": "teacher", "id": teacher_id}, *(demand_entity(d) for d in demands)),
            )
    return None


def diagnose_rules(
    model: Any,
    rule_constraints: dict[str, list[int]],
    problem: SolverInput,
    read_sessions: Callable[[Any], list[ScheduledSession]],
    cancelled: CancelCallback | None,
    *,
    seconds: float = 8,
) -> tuple[str, list[FailureExplanation], list[dict[str, Any]]]:
    from ortools.sat.python import cp_model

    if not rule_constraints:
        return "not_identified", [], []
    deadline = time.monotonic() + seconds
    clone = model.clone()
    clone.clear_objective()
    clone.clear_hints()
    flags = {}
    for rule_id, indexes in sorted(rule_constraints.items()):
        flag = clone.new_bool_var(f"diagnosis_{rule_id}")
        flags[rule_id] = flag
        for index in indexes:
            clone.proto.constraints[index].enforcement_literal.append(flag.index)

    def solve(disabled: str | None = None) -> tuple[Any, Any]:
        clone.clear_assumptions()
        clone.add_assumptions(
            [flag.Not() if key == disabled else flag for key, flag in flags.items()]
        )
        solver = cp_model.CpSolver()
        remaining = deadline - time.monotonic()
        if remaining <= 0 or (cancelled and cancelled()):
            return solver, cp_model.UNKNOWN
        solver.parameters.num_search_workers = 1
        solver.parameters.max_time_in_seconds = remaining
        return solver, solver.solve(clone)

    solver, status = solve()
    if status != cp_model.INFEASIBLE:
        return ("budget_exhausted" if status == cp_model.UNKNOWN else "not_identified"), [], []
    core = set(solver.sufficient_assumptions_for_infeasibility())
    ids = [rule_id for rule_id, flag in flags.items() if flag.index in core]
    if not ids:
        return "not_identified", [], []
    rules = {rule.id: rule for rule in problem.rules}
    related = []
    for rule_id in ids:
        rule = rules[rule_id]
        related.append({"type": "rule", "id": rule_id, "rule_type": rule.rule_type})
        keys = set(rule.parameters.get("requirement_ids", rule.scope.get("requirement_ids", [])))
        related.extend(
            demand_entity(d)
            for d in problem.demands
            if d.occurrence == 0 and (rule_id in d.rule_ids or d.requirement_id in keys)
        )
    failure = FailureExplanation(
        "schedule.conflicting_rules",
        "硬规则组合发生冲突",
        "所列规则与当前快照的基础限制同时生效时，无法排齐课表。",
        ("冲突集合可能包含冗余规则", "其他资源和时段约束仍然生效"),
        ("核对所列规则，查看单条规则解除后的预览",),
        tuple(related),
    )
    previews = []
    for rule_id in ids[:2]:
        candidate, result = solve(rule_id)
        preview = "not_verified"
        if result in {cp_model.FEASIBLE, cp_model.OPTIMAL}:
            relaxed = replace(
                problem,
                rules=tuple(
                    replace(rule, enabled=False) if rule.id == rule_id else rule
                    for rule in problem.rules
                ),
            )
            findings = ScheduleValidator().validate_solution(relaxed, read_sessions(candidate))
            if not any(finding.level == "hard" for finding in findings):
                preview = "feasible"
        previews.append({"rule_id": rule_id, "action": "disable_rule", "status": preview})
    return "identified", [failure], previews
