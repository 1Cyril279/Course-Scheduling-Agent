from __future__ import annotations

import threading
import time
from collections import defaultdict
from dataclasses import replace
from typing import Any

from backend.modules.scheduling.domain import (
    FailureExplanation,
    ScheduledSession,
    ScheduleSolution,
    SessionDemand,
)
from backend.solver.diagnosis import demand_entity, diagnose_rules, fixed_conflict
from backend.solver.ports import CancelCallback, ProgressCallback, SolverInput, SolverPort

try:
    from ortools.sat.python import cp_model
except ImportError:  # pragma: no cover - only used by constrained local environments
    cp_model = None


class CpSatSolver(SolverPort):
    def __init__(
        self,
        *,
        stop_after_first_feasible: bool = False,
        clear_objective_for_first_feasible: bool = False,
        initial_slot_hints: dict[str, int] | None = None,
    ) -> None:
        # Useful for bounded acceptance runs where a complete valid timetable
        # is the target; production callers keep optimizing by default.
        self.stop_after_first_feasible = stop_after_first_feasible
        self.clear_objective_for_first_feasible = clear_objective_for_first_feasible
        self.initial_slot_hints = initial_slot_hints or {}

    def solve(
        self,
        solver_input: SolverInput,
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
    ) -> ScheduleSolution:
        started = time.monotonic()
        if progress:
            progress("建立约束模型", 25, 0, False)
        if cancelled and cancelled():
            return ScheduleSolution(status="cancelled")
        if not solver_input.demands:
            return ScheduleSolution(
                status="infeasible",
                failures=[
                    FailureExplanation(
                        code="schedule.no_demands",
                        title="没有可排课程",
                        direct_reason="当前排课范围内没有课程课时需求。",
                        limitations=(),
                        remediations=("完善课程课时和任课关系",),
                    )
                ],
            )
        if cp_model is None:
            return ScheduleSolution(
                status="unavailable",
                failures=[
                    FailureExplanation(
                        code="schedule.solver_unavailable",
                        title="排课求解器不可用",
                        direct_reason="当前运行环境没有安装 OR-Tools，不能安全生成课表。",
                        limitations=("系统不会使用缺少完整规则支持的降级算法冒充可行解",),
                        remediations=("在排课 Worker 中安装并验证 OR-Tools",),
                    )
                ],
            )

        if solver_input.time_limit_seconds <= 0:
            return ScheduleSolution(status="unknown", metrics={"termination": "time_limit"})
        if len({d.id for d in solver_input.demands}) != len(solver_input.demands):
            return ScheduleSolution(status="model_invalid")
        if any(
            d.duration < 1
            or any(i < 0 or i >= len(solver_input.slots) for i in d.allowed_slot_indexes)
            for d in solver_input.demands
        ):
            return ScheduleSolution(status="model_invalid")
        known_rules = {
            "resource_unavailable",
            "fixed_activity",
            "simultaneous",
            "not_simultaneous",
            "fixed_time",
            "daily_maximum",
            "minimum_distribution",
            "precedence",
            "consecutive",
            "teacher_continuity",
            "teacher_compactness",
            "morning_preference",
            "slot_preference",
            "preserve_base_schedule",
        }
        if any(r.enabled and r.rule_type not in known_rules for r in solver_input.rules):
            return ScheduleSolution(status="model_invalid")

        # Large, highly symmetric school schedules can be hard for the full
        # occurrence model to enter.  A bounded compressed model may provide
        # a fully validated candidate; its assignments are used only as CP-SAT
        # hints and as a fallback if the full model times out without a solve.
        # Small inputs and callers with explicit hints keep their old path.
        warm_candidate: ScheduleSolution | None = None
        warm_metrics: dict[str, Any] = {}
        slot_hints = dict(self.initial_slot_hints)
        if (
            len(solver_input.demands) >= 400
            and not slot_hints
            and solver_input.time_limit_seconds >= 10
        ):
            from backend.solver.warm_start import compressed_candidate

            warm_budget = min(120.0, solver_input.time_limit_seconds * 0.1)
            warm_started = time.monotonic()
            warm_candidate = compressed_candidate(
                solver_input,
                time_limit_seconds=warm_budget,
                cancelled=cancelled,
            )
            warm_elapsed = time.monotonic() - warm_started
            warm_metrics = {
                "warm_start_attempted": True,
                "warm_start_budget_seconds": warm_budget,
                "warm_start_elapsed_seconds": warm_elapsed,
                "warm_start_candidate_found": warm_candidate is not None,
            }
            if warm_candidate is not None:
                warm_metrics.update(warm_candidate.metrics)
                slot_hints = {
                    session.demand.id: session.slot_index
                    for session in warm_candidate.sessions
                }
        elif slot_hints:
            warm_metrics = {
                "warm_start_attempted": False,
                "warm_start_explicit_hints": len(slot_hints),
            }
            if len(slot_hints) == len(solver_input.demands):
                demand_by_id = {demand.id: demand for demand in solver_input.demands}
                if all(
                    demand_id in demand_by_id
                    and slot_index in demand_by_id[demand_id].allowed_slot_indexes
                    for demand_id, slot_index in slot_hints.items()
                ):
                    hinted_sessions = [
                        ScheduledSession(demand, slot_hints[demand.id])
                        for demand in solver_input.demands
                    ]
                    from backend.solver.validator import ScheduleValidator

                    hinted_conflicts = ScheduleValidator().validate_solution(
                        solver_input, hinted_sessions
                    )
                    if not any(item.level == "hard" for item in hinted_conflicts):
                        warm_candidate = ScheduleSolution(
                            status="feasible",
                            sessions=hinted_sessions,
                            metrics={
                                "warm_start_method": "explicit_slot_hints",
                                "warm_start_hard_conflicts": 0,
                                "warm_start_soft_violations": sum(
                                    item.level == "soft" for item in hinted_conflicts
                                ),
                            },
                        )
                        warm_metrics.update(warm_candidate.metrics)
        model = cp_model.CpModel()
        slot_vars: dict[str, Any] = {}
        choice_vars: dict[tuple[str, int], Any] = {}
        slot_index_by_day_sequence = {
            (slot.day, slot.sequence): index for index, slot in enumerate(solver_input.slots)
        }

        covered_slots_cache: dict[tuple[str, int], tuple[int, ...]] = {}

        def covered_slots(demand: SessionDemand, start_index: int) -> tuple[int, ...]:
            cache_key = (demand.id, start_index)
            cached = covered_slots_cache.get(cache_key)
            if cached is not None:
                return cached
            start = solver_input.slots[start_index]
            if demand.duration == 1 and start.start_mode != "any":
                return ()
            if demand.duration > 1 and start.start_mode not in {"any", "block_only"}:
                return ()
            indexes: list[int] = []
            for offset in range(demand.duration):
                index = slot_index_by_day_sequence.get((start.day, start.sequence + offset))
                if index is None:
                    return ()
                current = solver_input.slots[index]
                if current.profile_key != start.profile_key:
                    return ()
                if offset and current.start_mode not in {"any", "continuation"}:
                    return ()
                if offset and not solver_input.slots[indexes[-1]].can_chain_next:
                    return ()
                indexes.append(index)
            result = tuple(indexes)
            covered_slots_cache[cache_key] = result
            return result

        starts_by_demand: dict[str, list[int]] = {}
        for demand in solver_input.demands:
            allowed = [
                index
                for index in demand.allowed_slot_indexes
                if len(covered_slots(demand, index)) == demand.duration
            ]
            if not allowed:
                return self._no_available_slot(demand)
            if demand.locked_slot_index is not None:
                if demand.locked_slot_index not in allowed:
                    return self._no_available_slot(demand)
                allowed = [demand.locked_slot_index]
            starts_by_demand[demand.id] = allowed
            domain = cp_model.Domain.FromValues(allowed)
            slot_vars[demand.id] = model.NewIntVarFromDomain(domain, f"slot_{demand.id}")
            for slot_index in allowed:
                chosen = model.NewBoolVar(f"choose_{demand.id}_{slot_index}")
                model.Add(slot_vars[demand.id] == slot_index).OnlyEnforceIf(chosen)
                model.Add(slot_vars[demand.id] != slot_index).OnlyEnforceIf(chosen.Not())
                choice_vars[(demand.id, slot_index)] = chosen
            model.AddExactlyOne(
                [choice_vars[(demand.id, slot_index)] for slot_index in allowed]
            )
            hint = slot_hints.get(demand.id)
            if hint in allowed:
                model.AddHint(slot_vars[demand.id], hint)
                for slot_index in allowed:
                    model.AddHint(
                        choice_vars[(demand.id, slot_index)],
                        int(slot_index == hint),
                    )

        # Strengthen the resource cliques when resource assignment is fixed.
        # For one-period demands, each teacher and each room can occupy at most
        # one start slot, so AllDifferent is an equivalent but stronger global
        # constraint than relying on pairwise occupancy sums alone.
        fixed_resource_demands: dict[tuple[str, str], list[str]] = defaultdict(list)
        for demand in solver_input.demands:
            if demand.duration != 1:
                continue
            teacher_ids = demand.candidate_teacher_ids or (demand.teacher_id,)
            room_ids = demand.candidate_room_ids or ((demand.room_id,) if demand.room_id else ())
            if len(teacher_ids) == 1:
                fixed_resource_demands[("teacher", teacher_ids[0])].append(demand.id)
            if len(room_ids) == 1:
                fixed_resource_demands[("room", room_ids[0])].append(demand.id)
        for demand_ids in fixed_resource_demands.values():
            if len(demand_ids) > 1:
                model.AddAllDifferent([slot_vars[demand_id] for demand_id in demand_ids])

        # Occurrences with exactly identical semantics are interchangeable.
        # Canonicalize their order to remove factorially many equivalent
        # schedules. The strict ordering is sound because these demands share
        # the same target/resource signature and cannot occupy one slot.
        if not solver_input.rules and all(
            demand.walking_group_id is None
            and demand.locked_slot_index is None
            and demand.preferred_slot_index is None
            for demand in solver_input.demands
        ):
            by_requirement: dict[str, list[SessionDemand]] = defaultdict(list)
            for demand in solver_input.demands:
                by_requirement[demand.requirement_id].append(demand)

            def symmetry_signature(demand: SessionDemand) -> tuple[Any, ...]:
                return (
                    demand.teacher_id,
                    demand.target_type,
                    demand.target_id,
                    demand.student_ids,
                    demand.room_id,
                    demand.room_type,
                    demand.duration,
                    demand.allowed_slot_indexes,
                    demand.candidate_teacher_ids,
                    demand.candidate_room_ids,
                    demand.resource_unavailable,
                    demand.importance_rank,
                    demand.importance_weight,
                    demand.time_preferences,
                    demand.available_slot_indexes,
                )

            for occurrences in by_requirement.values():
                ordered = sorted(occurrences, key=lambda item: item.occurrence)
                if len(ordered) < 2 or any(
                    symmetry_signature(item) != symmetry_signature(ordered[0])
                    for item in ordered[1:]
                ):
                    continue
                for left, right in zip(ordered, ordered[1:], strict=False):
                    model.Add(slot_vars[left.id] < slot_vars[right.id])

        # Resource choices are normally shared by all weekly occurrences of a
        # requirement.  A local replan can carry an explicit resource override
        # for a locked occurrence, though, and those overrides may legitimately
        # differ from the other occurrences.  In that case use one selector per
        # demand so the protected teacher/room is not silently replaced.
        candidate_sets: dict[tuple[str, str], set[tuple[str, ...]]] = defaultdict(set)
        for demand in solver_input.demands:
            candidate_sets[(demand.requirement_id, "teacher")].add(
                tuple(demand.candidate_teacher_ids or (demand.teacher_id,))
            )
            candidate_sets[(demand.requirement_id, "room")].add(
                tuple(demand.candidate_room_ids or ((demand.room_id,) if demand.room_id else ()))
            )
        per_demand_resources = {
            key for key, choices in candidate_sets.items() if len(choices) > 1
        }

        def resource_owner(demand: SessionDemand, kind: str) -> str:
            return (
                demand.id
                if (demand.requirement_id, kind) in per_demand_resources
                else demand.requirement_id
            )

        resource_selectors: dict[tuple[str, str, str], Any] = {}
        resources: dict[tuple[str, str], list[SessionDemand]] = defaultdict(list)
        initialized: set[tuple[str, str]] = set()
        for demand in solver_input.demands:
            for kind, candidates in (
                ("teacher", demand.candidate_teacher_ids or (demand.teacher_id,)),
                (
                    "room",
                    demand.candidate_room_ids or ((demand.room_id,) if demand.room_id else ()),
                ),
            ):
                for resource_id in candidates:
                    resources[(kind, resource_id)].append(demand)
                owner = resource_owner(demand, kind)
                key = (owner, kind)
                if candidates and key not in initialized:
                    variables = []
                    for resource_id in candidates:
                        variable = model.NewBoolVar(
                            f"resource_{kind}_{owner}_{resource_id}"
                        )
                        resource_selectors[(owner, kind, resource_id)] = variable
                        variables.append(variable)
                    model.AddExactlyOne(variables)
                    initialized.add(key)
            resources[("target", f"{demand.target_type}:{demand.target_id}")].append(demand)
            for student_id in demand.student_ids:
                resources[("student", student_id)].append(demand)
        conjunctions: dict[tuple[str, int, str, str], Any] = {}

        def resource_choice(demand: SessionDemand, start: int, kind: str, resource_id: str) -> Any:
            chosen = choice_vars[(demand.id, start)]
            selector = resource_selectors.get(
                (resource_owner(demand, kind), kind, resource_id)
            )
            if selector is None:
                return chosen
            key = (demand.id, start, kind, resource_id)
            if key not in conjunctions:
                both = model.NewBoolVar(f"occupancy_{demand.id}_{start}_{kind}_{resource_id}")
                model.Add(both <= chosen)
                model.Add(both <= selector)
                model.Add(both >= chosen + selector - 1)
                conjunctions[key] = both
            return conjunctions[key]

        seen_sets: set[tuple[str, ...]] = set()
        for (kind, resource_id), members in resources.items():
            if kind in {"student", "target"}:
                signature = tuple(sorted(d.id for d in members))
                if signature in seen_sets:
                    continue
                seen_sets.add(signature)
                if len(members) > 1 and all(item.duration == 1 for item in members):
                    model.AddAllDifferent([slot_vars[item.id] for item in members])
            occupied: dict[int, list[Any]] = defaultdict(list)
            for demand in members:
                for start_index in demand.allowed_slot_indexes:
                    if (demand.id, start_index) not in choice_vars:
                        continue
                    choice = resource_choice(demand, start_index, kind, resource_id)
                    for physical_slot in covered_slots(demand, start_index):
                        occupied[physical_slot].append(choice)
            for choices in occupied.values():
                if len(choices) > 1:
                    model.Add(sum(choices) <= 1)
        for demand in solver_input.demands:
            for kind, resource_id, unavailable_indexes in demand.resource_unavailable:
                for start in demand.allowed_slot_indexes:
                    if (demand.id, start) in choice_vars and set(unavailable_indexes).intersection(
                        covered_slots(demand, start)
                    ):
                        model.Add(resource_choice(demand, start, kind, resource_id) == 0)
        for teacher_id, maximum in solver_input.teacher_capacities:
            quantities = []
            for demand in solver_input.demands:
                selector = resource_selectors.get(
                    (resource_owner(demand, "teacher"), "teacher", teacher_id)
                )
                if selector is not None:
                    quantities.append(selector * demand.duration)
            model.Add(sum(quantities) <= maximum)

        demands = list(solver_input.demands)
        walking: dict[tuple[str, int], list[SessionDemand]] = defaultdict(list)
        for demand in demands:
            if demand.walking_group_id:
                walking[(demand.walking_group_id, demand.occurrence)].append(demand)
        for members in walking.values():
            first = members[0]
            for member in members[1:]:
                if first.duration != member.duration:
                    return ScheduleSolution(
                        status="model_invalid", metrics={"reason": "walking_duration_mismatch"}
                    )
                model.Add(slot_vars[first.id] == slot_vars[member.id])

        demands_by_requirement: dict[str, list[SessionDemand]] = defaultdict(list)
        for demand in demands:
            demands_by_requirement[demand.requirement_id].append(demand)
        slot_lookup = {slot.key: index for index, slot in enumerate(solver_input.slots)}
        slot_lookup.update(
            {f"{slot.day}:{slot.sequence}": index for index, slot in enumerate(solver_input.slots)}
        )

        occupancy_cache: dict[tuple[str, int], list[Any]] = {}
        teacher_slot_terms: dict[tuple[str, int], list[Any]] = defaultdict(list)

        # Build teacher occupancy terms once. The previous implementation
        # re-scanned every demand and every allowed start for each teacher
        # slot, which became quadratic for full-school imports with daily
        # teacher limits.
        for demand in demands:
            teacher_ids = demand.candidate_teacher_ids or (demand.teacher_id,)
            for start_index in demand.allowed_slot_indexes:
                if (demand.id, start_index) not in choice_vars:
                    continue
                for physical_slot in covered_slots(demand, start_index):
                    day = solver_input.slots[physical_slot].day
                    for teacher_id in teacher_ids:
                        teacher_slot_terms[(teacher_id, physical_slot)].append(
                            resource_choice(demand, start_index, "teacher", teacher_id)
                        )

        def teacher_day_occupancy(teacher_id: str, day: int) -> list[Any]:
            """One BoolVar per physical slot of a day, true when the teacher teaches it."""
            key = (teacher_id, day)
            cached = occupancy_cache.get(key)
            if cached is not None:
                return cached
            day_slots = sorted(
                (
                    (index, slot)
                    for index, slot in enumerate(solver_input.slots)
                    if slot.day == day
                ),
                key=lambda pair: pair[1].sequence,
            )
            occupancy: list[Any] = []
            for slot_index, _ in day_slots:
                choices = teacher_slot_terms.get((teacher_id, slot_index), [])
                occupied = model.NewBoolVar(f"occ_{teacher_id}_{day}_{slot_index}")
                model.Add(occupied == sum(choices))
                occupancy.append(occupied)
            occupancy_cache[key] = occupancy
            return occupancy

        # Hard per-teacher limits carried on the teacher record. These are the
        # imported 每日课时上限 / 连续课时上限 / 连堂许可 values.
        teaching_days = sorted({slot.day for slot in solver_input.slots})
        for teacher_id, maximum in solver_input.teacher_daily_maximums:
            for day in teaching_days:
                model.Add(sum(teacher_day_occupancy(teacher_id, day)) <= maximum)
        for teacher_id, maximum in solver_input.teacher_consecutive_maximums:
            for day in teaching_days:
                day_occupancy = teacher_day_occupancy(teacher_id, day)
                for index in range(max(0, len(day_occupancy) - maximum)):
                    model.Add(sum(day_occupancy[index : index + maximum + 1]) <= maximum)
        forbidden_double = set(solver_input.teacher_double_period_forbidden)
        if forbidden_double:
            for demand in demands:
                if demand.duration <= 1:
                    continue
                for teacher_id in demand.candidate_teacher_ids or (demand.teacher_id,):
                    if teacher_id not in forbidden_double:
                        continue
                    for start_index in demand.allowed_slot_indexes:
                        if (demand.id, start_index) in choice_vars:
                            model.Add(
                                resource_choice(demand, start_index, "teacher", teacher_id) == 0
                            )

        penalties: list[Any] = []
        preference_layers: dict[int, list[Any]] = defaultdict(list)
        preserve_penalties: list[Any] = []
        explicitly_preserved: set[str] = set()

        for demand in demands:
            for band_id, policy, priority in demand.time_preferences:
                matching = [
                    choice_vars[(demand.id, index)]
                    for index in demand.allowed_slot_indexes
                    if (demand.id, index) in choice_vars
                    and any(
                        band_id in solver_input.slots[covered].time_band_ids
                        for covered in covered_slots(demand, index)
                    )
                ]
                coefficient = max(1, demand.importance_weight) * max(1, priority)
                if policy == "forbidden":
                    for item in matching:
                        model.Add(item == 0)
                elif policy == "avoid":
                    preference_layers[demand.importance_rank].extend(
                        item * coefficient for item in matching
                    )
                elif policy == "preferred":
                    preference_layers[demand.importance_rank].append(
                        (1 - sum(matching)) * coefficient
                    )

        # Soft preference for a teacher's declared 偏好时间. Penalise each session
        # placed outside every slot the teacher asked for; never a hard block.
        teacher_preference_penalties: list[Any] = []
        for teacher_id, preferred_keys in solver_input.teacher_preferred_slots:
            preferred_indexes = {
                slot_lookup[key] for key in preferred_keys if key in slot_lookup
            }
            for demand in demands:
                if teacher_id not in (demand.candidate_teacher_ids or (demand.teacher_id,)):
                    continue
                for start_index in demand.allowed_slot_indexes:
                    if (demand.id, start_index) not in choice_vars:
                        continue
                    if preferred_indexes.intersection(covered_slots(demand, start_index)):
                        continue
                    teacher_preference_penalties.append(
                        resource_choice(demand, start_index, "teacher", teacher_id)
                    )

        def weighted(expression: Any, rule: Any) -> None:
            destination = (
                preserve_penalties if rule.rule_type == "preserve_base_schedule" else penalties
            )
            destination.append(expression * max(1, int(rule.weight_level)))

        def selected_demands(rule: Any) -> list[SessionDemand]:
            explicit_ids = set(
                rule.parameters.get("requirement_ids", rule.scope.get("requirement_ids", []))
            )
            return [
                demand
                for demand in demands
                if rule.id in demand.rule_ids or demand.requirement_id in explicit_ids
            ]

        diagnostic_constraints: dict[str, list[int]] = defaultdict(list)

        def record_diagnostic(rule: Any, constraint: Any) -> None:
            if rule.rule_type in {"simultaneous", "not_simultaneous", "precedence"}:
                diagnostic_constraints[rule.id].append(constraint.index)

        def equality_rule(left: Any, right: Any, rule: Any, name: str) -> None:
            if rule.hardness == "hard":
                record_diagnostic(rule, model.Add(left == right))
                return
            violation = model.NewBoolVar(f"violate_{name}")
            model.Add(left != right).OnlyEnforceIf(violation)
            model.Add(left == right).OnlyEnforceIf(violation.Not())
            weighted(violation, rule)

        for rule in solver_input.rules:
            if not rule.enabled:
                continue
            requirement_ids = list(
                rule.parameters.get("requirement_ids", rule.scope.get("requirement_ids", []))
            )
            selected = selected_demands(rule)
            if not selected and rule.scope.get("type") == "all":
                selected = demands
            if not selected and rule.scope.get("teacher_ids"):
                selected = [d for d in demands if d.teacher_id in rule.scope["teacher_ids"]]
            if not selected and rule.rule_type != "precedence":
                return ScheduleSolution(
                    status="model_invalid", metrics={"rule_id": rule.id, "reason": "empty_scope"}
                )
            if rule.rule_type in {"resource_unavailable", "fixed_activity"}:
                blocked = {
                    slot_lookup[item]
                    for item in rule.parameters.get("slots", [])
                    if item in slot_lookup
                }
                for demand in selected:
                    for start_index in demand.allowed_slot_indexes:
                        choice = choice_vars.get((demand.id, start_index))
                        if choice is None:
                            continue
                        if not blocked.intersection(covered_slots(demand, start_index)):
                            continue
                        if rule.hardness == "hard":
                            model.Add(choice == 0)
                        else:
                            weighted(choice, rule)
                continue
            if rule.rule_type == "simultaneous" and len(requirement_ids) >= 2:
                groups = [
                    demands_by_requirement[item]
                    for item in requirement_ids
                    if item in demands_by_requirement
                ]
                if len(groups) < 2 or len({len(g) for g in groups}) != 1:
                    return ScheduleSolution(
                        status="model_invalid",
                        metrics={"rule_id": rule.id, "reason": "synchronization_count"},
                    )
                for occurrence in range(min(len(group) for group in groups)):
                    first = groups[0][occurrence]
                    for group in groups[1:]:
                        if first.duration != group[occurrence].duration:
                            return ScheduleSolution(
                                status="model_invalid",
                                metrics={"reason": "synchronized_duration_mismatch"},
                            )
                        equality_rule(
                            slot_vars[first.id],
                            slot_vars[group[occurrence].id],
                            rule,
                            f"{rule.id}_{occurrence}_{group[occurrence].id}",
                        )
            elif rule.rule_type == "not_simultaneous" and len(requirement_ids) >= 2:
                groups = [
                    demands_by_requirement[item]
                    for item in requirement_ids
                    if item in demands_by_requirement
                ]
                for group_index, left_group in enumerate(groups):
                    for right_group in groups[group_index + 1 :]:
                        for left in left_group:
                            for right in right_group:
                                for left_start in left.allowed_slot_indexes:
                                    left_choice = choice_vars.get((left.id, left_start))
                                    if left_choice is None:
                                        continue
                                    for right_start in right.allowed_slot_indexes:
                                        right_choice = choice_vars.get((right.id, right_start))
                                        if right_choice is None or not set(
                                            covered_slots(left, left_start)
                                        ).intersection(covered_slots(right, right_start)):
                                            continue
                                        if rule.hardness == "hard":
                                            record_diagnostic(
                                                rule, model.Add(left_choice + right_choice <= 1)
                                            )
                                        else:
                                            overlap = model.NewBoolVar(
                                                "overlap_"
                                                f"{rule.id}_{left.id}_{left_start}_"
                                                f"{right.id}_{right_start}"
                                            )
                                            model.AddBoolAnd(
                                                [left_choice, right_choice]
                                            ).OnlyEnforceIf(overlap)
                                            model.AddBoolOr(
                                                [
                                                    left_choice.Not(),
                                                    right_choice.Not(),
                                                ]
                                            ).OnlyEnforceIf(overlap.Not())
                                            weighted(overlap, rule)
            elif rule.rule_type == "fixed_time":
                target_slot = slot_lookup.get(str(rule.parameters.get("slot", "")))
                if target_slot is None:
                    return ScheduleSolution(
                        status="model_invalid",
                        metrics={"rule_id": rule.id, "reason": "unknown_slot"},
                    )
                if target_slot is not None:
                    occurrence = int(rule.parameters.get("occurrence", 0))
                    fixed = [item for item in selected if item.occurrence == occurrence]
                    for item in fixed:
                        equality_rule(
                            slot_vars[item.id],
                            target_slot,
                            rule,
                            f"{rule.id}_{item.id}",
                        )
            elif rule.rule_type == "daily_maximum":
                maximum = int(rule.parameters.get("maximum", 1))
                affected_ids = requirement_ids or sorted({item.requirement_id for item in selected})
                for requirement_id in affected_ids:
                    for day in {slot.day for slot in solver_input.slots}:
                        day_choices = [
                            choice_vars[(demand.id, slot_index)] * demand.duration
                            for demand in demands_by_requirement[requirement_id]
                            for slot_index in demand.allowed_slot_indexes
                            if (demand.id, slot_index) in choice_vars
                            and solver_input.slots[slot_index].day == day
                        ]
                        if day_choices:
                            if rule.hardness == "hard":
                                model.Add(sum(day_choices) <= maximum)
                            else:
                                excess = model.NewIntVar(
                                    0,
                                    sum(d.duration for d in demands_by_requirement[requirement_id]),
                                    f"excess_{rule.id}_{requirement_id}_{day}",
                                )
                                model.Add(excess >= sum(day_choices) - maximum)
                                weighted(excess, rule)
            elif rule.rule_type == "minimum_distribution":
                minimum_days = int(rule.parameters.get("days", 1))
                affected_ids = requirement_ids or sorted({item.requirement_id for item in selected})
                for requirement_id in affected_ids:
                    day_active: list[Any] = []
                    for day in {slot.day for slot in solver_input.slots}:
                        day_choices = [
                            choice_vars[(demand.id, slot_index)]
                            for demand in demands_by_requirement[requirement_id]
                            for slot_index in demand.allowed_slot_indexes
                            if (demand.id, slot_index) in choice_vars
                            and solver_input.slots[slot_index].day == day
                        ]
                        if day_choices:
                            active = model.NewBoolVar(f"active_{rule.id}_{requirement_id}_{day}")
                            model.AddMaxEquality(active, day_choices)
                            day_active.append(active)
                    if rule.hardness == "hard":
                        model.Add(sum(day_active) >= minimum_days)
                    else:
                        shortfall = model.NewIntVar(
                            0, minimum_days, f"shortfall_{rule.id}_{requirement_id}"
                        )
                        model.Add(shortfall >= minimum_days - sum(day_active))
                        weighted(shortfall, rule)
            elif rule.rule_type == "precedence":
                before = demands_by_requirement.get(
                    str(rule.parameters.get("before_requirement_id")), []
                )
                after = demands_by_requirement.get(
                    str(rule.parameters.get("after_requirement_id")), []
                )
                occurrence = int(rule.parameters.get("occurrence", 0))
                preceding = next((d for d in before if d.occurrence == occurrence), None)
                following = next((d for d in after if d.occurrence == occurrence), None)
                if preceding is None or following is None:
                    return ScheduleSolution(
                        status="model_invalid",
                        metrics={"rule_id": rule.id, "reason": "unresolved_precedence"},
                    )
                ranks = [slot.day * 10000 + slot.sequence for slot in solver_input.slots]
                left_time = model.NewIntVar(0, 70000, f"before_{rule.id}")
                right_time = model.NewIntVar(0, 70000, f"after_{rule.id}")
                model.AddElement(slot_vars[preceding.id], ranks, left_time)
                model.AddElement(slot_vars[following.id], ranks, right_time)
                if rule.hardness == "hard":
                    record_diagnostic(
                        rule, model.Add(left_time + preceding.duration <= right_time)
                    )
                else:
                    violation = model.NewBoolVar(f"violate_{rule.id}")
                    model.Add(left_time + preceding.duration > right_time).OnlyEnforceIf(violation)
                    model.Add(left_time + preceding.duration <= right_time).OnlyEnforceIf(
                        violation.Not()
                    )
                    weighted(violation, rule)
            elif rule.rule_type == "consecutive":
                if "block_length" in rule.parameters:
                    continue
                count = int(rule.parameters.get("duration", 2))
                affected_ids = requirement_ids or sorted({item.requirement_id for item in selected})
                valid_pairs = [
                    (left_index, right_index)
                    for left_index, left_slot in enumerate(solver_input.slots)
                    for right_index, right_slot in enumerate(solver_input.slots)
                    if left_slot.day == right_slot.day
                    and right_slot.sequence == left_slot.sequence + 1
                    and left_slot.profile_key == right_slot.profile_key
                    and left_slot.can_chain_next
                ]
                for requirement_id in affected_ids:
                    group = demands_by_requirement[requirement_id][:count]
                    for index in range(len(group) - 1):
                        constraint = model.AddAllowedAssignments(
                            [slot_vars[group[index].id], slot_vars[group[index + 1].id]],
                            valid_pairs,
                        )
                        if rule.hardness == "soft":
                            violation = model.NewBoolVar(
                                f"violate_{rule.id}_{requirement_id}_{index}"
                            )
                            constraint.OnlyEnforceIf(violation.Not())
                            weighted(violation, rule)
            elif rule.rule_type in {"teacher_continuity", "teacher_compactness"}:
                teacher_filter_ids = set(rule.scope.get("teacher_ids", []))
                affected = [
                    item
                    for item in selected or demands
                    if not teacher_filter_ids
                    or bool(
                        teacher_filter_ids.intersection(
                            item.candidate_teacher_ids or (item.teacher_id,)
                        )
                    )
                ]
                by_teacher: dict[str, list[SessionDemand]] = defaultdict(list)
                for item in affected:
                    for candidate_id in item.candidate_teacher_ids or (item.teacher_id,):
                        if not teacher_filter_ids or candidate_id in teacher_filter_ids:
                            by_teacher[candidate_id].append(item)
                for teacher_id, teacher_demands in by_teacher.items():
                    for day in {slot.day for slot in solver_input.slots}:
                        day_slots = sorted(
                            [
                                (index, slot)
                                for index, slot in enumerate(solver_input.slots)
                                if slot.day == day
                            ],
                            key=lambda pair: pair[1].sequence,
                        )
                        occupancy: list[Any] = []
                        for slot_index, _ in day_slots:
                            choices = [
                                resource_choice(item, start_index, "teacher", teacher_id)
                                for item in teacher_demands
                                for start_index in item.allowed_slot_indexes
                                if (item.id, start_index) in choice_vars
                                and slot_index in covered_slots(item, start_index)
                            ]
                            occupied = model.NewBoolVar(
                                f"occupied_{rule.id}_{teacher_id}_{day}_{slot_index}"
                            )
                            model.Add(occupied == sum(choices))
                            occupancy.append(occupied)
                        if rule.rule_type == "teacher_continuity":
                            maximum = int(rule.parameters.get("maximum", 1))
                            for index in range(max(0, len(occupancy) - maximum)):
                                window = occupancy[index : index + maximum + 1]
                                if rule.hardness == "hard":
                                    model.Add(sum(window) <= maximum)
                                else:
                                    excess = model.NewIntVar(
                                        0,
                                        1,
                                        f"continuity_{rule.id}_{teacher_id}_{day}_{index}",
                                    )
                                    model.Add(excess >= sum(window) - maximum)
                                    weighted(excess, rule)
                        else:
                            for index in range(1, len(occupancy) - 1):
                                before = model.NewBoolVar(
                                    f"before_{rule.id}_{teacher_id}_{day}_{index}"
                                )
                                after = model.NewBoolVar(
                                    f"after_{rule.id}_{teacher_id}_{day}_{index}"
                                )
                                model.AddMaxEquality(before, occupancy[:index])
                                model.AddMaxEquality(after, occupancy[index + 1 :])
                                gap = model.NewBoolVar(f"gap_{rule.id}_{teacher_id}_{day}_{index}")
                                model.AddBoolAnd(
                                    [
                                        before,
                                        occupancy[index].Not(),
                                        after,
                                    ]
                                ).OnlyEnforceIf(gap)
                                model.AddBoolOr(
                                    [
                                        before.Not(),
                                        occupancy[index],
                                        after.Not(),
                                    ]
                                ).OnlyEnforceIf(gap.Not())
                                if rule.hardness == "hard":
                                    model.Add(gap == 0)
                                else:
                                    weighted(gap, rule)
            elif rule.rule_type == "morning_preference":
                for item in selected:
                    for slot_index in item.allowed_slot_indexes:
                        choice = choice_vars.get((item.id, slot_index))
                        if choice is not None and any(
                            (
                                solver_input.slots[covered_index].segment
                                not in {"morning", "early_study"}
                                if solver_input.slots[covered_index].segment
                                else solver_input.slots[covered_index].sequence > 4
                            )
                            for covered_index in covered_slots(item, slot_index)
                        ):
                            if rule.hardness == "hard":
                                model.Add(choice == 0)
                            else:
                                weighted(choice, rule)
            elif rule.rule_type == "slot_preference":
                preferred_indexes = {
                    slot_lookup[str(item)]
                    for item in rule.parameters.get("slots", [])
                    if str(item) in slot_lookup
                }
                for item in selected:
                    for slot_index in item.allowed_slot_indexes:
                        choice = choice_vars.get((item.id, slot_index))
                        if choice is not None and slot_index not in preferred_indexes:
                            if rule.hardness == "hard":
                                model.Add(choice == 0)
                            else:
                                weighted(choice, rule)
            elif rule.rule_type == "preserve_base_schedule":
                for item in selected:
                    if item.preferred_slot_index is None:
                        continue
                    explicitly_preserved.add(item.id)
                    if rule.hardness == "hard":
                        model.Add(slot_vars[item.id] == item.preferred_slot_index)
                    else:
                        changed = model.NewBoolVar(f"preserve_rule_{rule.id}_{item.id}")
                        model.Add(slot_vars[item.id] != item.preferred_slot_index).OnlyEnforceIf(
                            changed
                        )
                        model.Add(slot_vars[item.id] == item.preferred_slot_index).OnlyEnforceIf(
                            changed.Not()
                        )
                        weighted(changed, rule)

        for demand in demands:
            if demand.preferred_slot_index is None or demand.id in explicitly_preserved:
                continue
            preferred = model.NewBoolVar(f"preserve_{demand.id}")
            model.Add(slot_vars[demand.id] != demand.preferred_slot_index).OnlyEnforceIf(preferred)
            model.Add(slot_vars[demand.id] == demand.preferred_slot_index).OnlyEnforceIf(
                preferred.Not()
            )
            preserve_penalties.append(preferred)
        layers = [("preserve", preserve_penalties)] if preserve_penalties else []
        layers.extend(
            (f"priority_{rank}", preference_layers[rank]) for rank in sorted(preference_layers)
        )
        if teacher_preference_penalties:
            layers.append(("teacher_preference", teacher_preference_penalties))
        if penalties:
            layers.append(("rules", penalties))
        if not layers:
            layers = [("feasibility", [])]
        clear_objective = (
            self.stop_after_first_feasible and self.clear_objective_for_first_feasible
        )
        if clear_objective:
            model.clear_objective()
            layers = [("feasibility", [])]
        solver = cp_model.CpSolver()
        def read_sessions(solver: Any) -> list[ScheduledSession]:
            return [
                ScheduledSession(
                    demand=replace(
                        demand,
                        teacher_id=next(
                            (
                                rid
                                for (req, kind, rid), variable in resource_selectors.items()
                                if req == resource_owner(demand, "teacher")
                                and kind == "teacher"
                                and solver.Value(variable)
                            ),
                            demand.teacher_id,
                        ),
                        room_id=next(
                            (
                                rid
                                for (req, kind, rid), variable in resource_selectors.items()
                                if req == resource_owner(demand, "room")
                                and kind == "room"
                                and solver.Value(variable)
                            ),
                            demand.room_id,
                        ),
                    ),
                    slot_index=solver.Value(slot_vars[demand.id]),
                )
                for demand in demands
            ]

        deadline = started + solver_input.time_limit_seconds
        first_solution_time: float | None = None
        layer_results: list[dict[str, Any]] = []

        class SolutionObserver(cp_model.CpSolverSolutionCallback):  # type: ignore[misc]
            def on_solution_callback(self) -> None:
                nonlocal first_solution_time
                if first_solution_time is None:
                    first_solution_time = time.monotonic() - started
                if self_solver.stop_after_first_feasible:
                    self.StopSearch()

        self_solver = self
        observer = SolutionObserver()
        if progress:
            progress("寻找完整可行解", 50, 0, False)
        monitor_finished = threading.Event()

        def monitor_cancellation() -> None:
            while not monitor_finished.wait(0.25):
                if cancelled and cancelled():
                    solver.StopSearch()
                    return

        monitor = threading.Thread(
            target=monitor_cancellation,
            name="cp-sat-cancellation-monitor",
            daemon=True,
        )
        monitor.start()
        best_solver = None
        all_optimal = True
        status = cp_model.UNKNOWN
        try:
            for name, expressions in layers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    all_optimal = False
                    break
                solver = cp_model.CpSolver()
                solver.parameters.max_time_in_seconds = remaining
                solver.parameters.num_search_workers = solver_input.num_workers
                solver.parameters.random_seed = solver_input.random_seed
                objective = sum(expressions)
                if expressions:
                    model.Minimize(objective)
                else:
                    model.clear_objective()
                status = solver.Solve(model, observer)
                if status not in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
                    all_optimal = False
                    break
                best_solver = solver
                layer_results.append(
                    {
                        "name": name,
                        "objective": solver.ObjectiveValue(),
                        "bound": solver.BestObjectiveBound(),
                        "optimal": (
                            status == cp_model.OPTIMAL and not self.stop_after_first_feasible
                        ),
                    }
                )
                if status != cp_model.OPTIMAL:
                    all_optimal = False
                    break
                model.Add(objective == round(solver.ObjectiveValue()))
        finally:
            monitor_finished.set()
            monitor.join(timeout=1)
        if cancelled and cancelled():
            return ScheduleSolution(status="cancelled")
        if best_solver is None:
            if status == cp_model.UNKNOWN and warm_candidate is not None:
                return ScheduleSolution(
                    status="feasible",
                    sessions=warm_candidate.sessions,
                    # The compressed/explicit candidate is only known to be
                    # feasible; it has not been optimized by the full model.
                    score=0,
                    metrics={
                        **warm_metrics,
                        "wall_time": time.monotonic() - started,
                        "raw_status": solver.StatusName(status),
                        "warm_start_fallback": True,
                        "objective_cleared_for_feasibility": clear_objective,
                    },
                )
            result_status = (
                "infeasible"
                if status == cp_model.INFEASIBLE
                else "model_invalid"
                if status == cp_model.MODEL_INVALID
                else "unknown"
            )
            diagnosis: dict[str, Any] = {}
            failures: list[FailureExplanation] = []
            if result_status == "infeasible":
                direct = fixed_conflict(solver_input, starts_by_demand, covered_slots)
                if direct:
                    diagnosis["diagnosis_status"] = "identified"
                    failures = [direct]
                else:
                    diagnostic_status, failures, previews = diagnose_rules(
                        model, diagnostic_constraints, solver_input, read_sessions, cancelled
                    )
                    diagnosis.update(diagnosis_status=diagnostic_status, repair_previews=previews)
                    if not failures:
                        failures = self._capacity_failures(solver_input)
            if cancelled and cancelled():
                return ScheduleSolution(status="cancelled")
            return ScheduleSolution(
                status=result_status,
                failures=failures,
                metrics={
                    "wall_time": time.monotonic() - started,
                    "raw_status": solver.StatusName(status),
                    **diagnosis,
                },
            )
        solver = best_solver
        sessions = read_sessions(solver)
        score = 0 if clear_objective else max(0, 100 - int(solver.ObjectiveValue()))
        if progress:
            progress("已找到完整方案", 85, score, True)
        return ScheduleSolution(
            status=(
                "feasible"
                if self.stop_after_first_feasible
                else "optimal"
                if all_optimal
                else "feasible"
            ),
            sessions=sessions,
            score=score,
            metrics={
                "objective": solver.ObjectiveValue(),
                "wall_time": time.monotonic() - started,
                "first_solution_seconds": first_solution_time,
                "layers": layer_results,
                "objective_cleared_for_feasibility": clear_objective,
                "random_seed": solver_input.random_seed,
                "bound": solver.BestObjectiveBound(),
                **warm_metrics,
            },
        )

    def _no_available_slot(self, demand: SessionDemand) -> ScheduleSolution:
        return ScheduleSolution(
            status="infeasible",
            metrics={"diagnosis_status": "identified"},
            failures=[
                FailureExplanation(
                    code="schedule.no_available_slot",
                    title="课程没有可用时段",
                    direct_reason=f"该课程第 {demand.occurrence + 1} 次课没有合法起始时段。",
                    related_entities=(demand_entity(demand), *demand.diagnostic_sources),
                    limitations=("教师、班级、教室或规则占用了全部教学时段",),
                    remediations=("检查不可排时间", "增加教学时段", "调整固定活动"),
                )
            ],
        )

    def _capacity_failures(self, solver_input: SolverInput) -> list[FailureExplanation]:
        teacher_counts: dict[str, int] = defaultdict(int)
        for demand in solver_input.demands:
            teacher_counts[demand.teacher_id] += 1
        limitations = [
            f"教师 {teacher_id} 需要安排 {count} 节课程"
            for teacher_id, count in sorted(
                teacher_counts.items(), key=lambda item: item[1], reverse=True
            )[:5]
        ]
        return [
            FailureExplanation(
                code="schedule.infeasible",
                title="当前硬约束下无法生成完整课表",
                direct_reason="教师、学生、班级、教室和同步走班条件没有共同可行解。",
                limitations=tuple(limitations),
                remediations=("运行排课前检查", "放宽不可排时间", "调整走班组或教室"),
            )
        ]
