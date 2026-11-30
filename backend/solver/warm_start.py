"""Find a validated feasibility hint by compressing interchangeable occurrences.

The main solver retains its complete model and objectives. This bounded helper
only applies to identical single-period occurrences with fixed resources and no
custom rules. It never reports optimality for the scheduling objective.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from dataclasses import replace

from backend.modules.scheduling.domain import ScheduledSession, ScheduleSolution, SessionDemand
from backend.solver.ports import CancelCallback, SolverInput
from backend.solver.validator import ScheduleValidator


def compressed_candidate(
    problem: SolverInput,
    *,
    time_limit_seconds: float,
    cancelled: CancelCallback | None = None,
) -> ScheduleSolution | None:
    if (
        time_limit_seconds <= 0
        or not problem.demands
        or problem.rules
        or (cancelled and cancelled())
        or any(
            d.duration != 1
            or d.candidate_teacher_ids
            or d.candidate_room_ids
            or d.walking_group_id is not None
            or d.locked_slot_index is not None
            for d in problem.demands
        )
    ):
        return None
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return None
    started = time.monotonic()
    groups: dict[str, list[SessionDemand]] = defaultdict(list)
    for demand in problem.demands:
        groups[demand.requirement_id].append(demand)
    for demands in groups.values():
        reference = replace(demands[0], id="", occurrence=0)
        if any(replace(d, id="", occurrence=0) != reference for d in demands):
            return None
        if len({d.occurrence for d in demands}) != len(demands):
            return None
    teacher_counts: dict[str, int] = defaultdict(int)
    for demand in problem.demands:
        teacher_counts[demand.teacher_id] += 1
    if any(teacher_counts[t] > limit for t, limit in problem.teacher_capacities):
        return None

    resources: dict[tuple[str, str], set[str]] = defaultdict(set)
    model = cp_model.CpModel()
    chosen = {}
    for requirement_id, demands in groups.items():
        demand = demands[0]
        allowed = set(demand.allowed_slot_indexes)
        allowed = {
            i
            for i in allowed
            if 0 <= i < len(problem.slots) and problem.slots[i].start_mode == "any"
        }
        for kind, resource_id, blocked in demand.resource_unavailable:
            assigned = demand.teacher_id if kind == "teacher" else demand.room_id
            if assigned == resource_id:
                allowed.difference_update(blocked)
        if len(allowed) < len(demands):
            return None
        for slot in sorted(allowed):
            chosen[requirement_id, slot] = model.NewBoolVar(f"subset_{requirement_id}_{slot}")
        model.Add(sum(chosen[requirement_id, i] for i in sorted(allowed)) == len(demands))
        keys = [
            ("teacher", demand.teacher_id),
            ("target", f"{demand.target_type}:{demand.target_id}"),
        ]
        if demand.room_id:
            keys.append(("room", demand.room_id))
        keys.extend(("student", s) for s in demand.student_ids)
        for key in keys:
            resources[key].add(requirement_id)
    seen: set[tuple[str, ...]] = set()
    for members in resources.values():
        signature = tuple(sorted(members))
        if signature in seen:
            continue
        seen.add(signature)
        for index in range(len(problem.slots)):
            choices = [chosen[r, index] for r in signature if (r, index) in chosen]
            if len(choices) > 1:
                model.AddAtMostOne(choices)
    daily = dict(problem.teacher_daily_maximums)
    consecutive = dict(problem.teacher_consecutive_maximums)
    by_day: dict[int, list[int]] = defaultdict(list)
    for index, period_slot in enumerate(problem.slots):
        by_day[period_slot.day].append(index)
    for (kind, teacher), members in resources.items():
        if kind != "teacher":
            continue
        for indices in by_day.values():
            if teacher in daily:
                model.Add(
                    sum(chosen[r, i] for r in members for i in indices if (r, i) in chosen)
                    <= daily[teacher]
                )
            if teacher in consecutive:
                maximum = consecutive[teacher]
                by_sequence = {problem.slots[i].sequence: i for i in indices}
                for start in sorted(by_sequence):
                    if all(start + offset in by_sequence for offset in range(maximum + 1)):
                        window = [by_sequence[start + offset] for offset in range(maximum + 1)]
                        model.Add(
                            sum(chosen[r, i] for r in members for i in window if (r, i) in chosen)
                            <= maximum
                        )
    if cancelled and cancelled():
        return None
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = min(4, max(1, problem.num_workers))
    solver.parameters.random_seed = problem.random_seed
    solver.parameters.max_time_in_seconds = max(
        0.001, time_limit_seconds - (time.monotonic() - started)
    )
    solver.parameters.stop_after_first_solution = True
    finished = threading.Event()

    def watch_cancel() -> None:
        while not finished.wait(0.2):
            if cancelled and cancelled():
                solver.StopSearch()
                break

    monitor = threading.Thread(target=watch_cancel, daemon=True) if cancelled else None
    if monitor:
        monitor.start()
    try:
        status = solver.Solve(model)
    finally:
        finished.set()
        if monitor:
            monitor.join(timeout=1)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL) or (cancelled and cancelled()):
        return None
    sessions: list[ScheduledSession] = []
    for requirement_id, demands in groups.items():
        slots = sorted(
            i
            for (r, i), variable in chosen.items()
            if r == requirement_id and solver.Value(variable)
        )
        sessions.extend(
            ScheduledSession(d, i)
            for d, i in zip(sorted(demands, key=lambda d: d.occurrence), slots, strict=True)
        )
    conflicts = ScheduleValidator().validate_solution(problem, sessions)
    if any(item.level == "hard" for item in conflicts):
        return None
    return ScheduleSolution(
        status="feasible",
        sessions=sessions,
        metrics={
            "warm_start_method": "homogeneous_requirement_slot_subset",
            "warm_start_seconds": time.monotonic() - started,
            "warm_start_requirements": len(groups),
            "warm_start_variables": len(chosen),
            "warm_start_soft_violations": sum(item.level == "soft" for item in conflicts),
            "warm_start_hard_conflicts": 0,
        },
    )
