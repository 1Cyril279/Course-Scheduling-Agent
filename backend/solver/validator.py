from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from backend.modules.academic.domain import Slot
from backend.modules.scheduling.domain import ScheduledSession
from backend.solver.ports import SolverInput


@dataclass(frozen=True, slots=True)
class ValidationConflict:
    code: str
    level: str
    message: str
    demand_ids: tuple[str, ...]


class ScheduleValidator:
    """Independent post-solve validator; it does not use solver constraints."""

    def validate(
        self, sessions: list[ScheduledSession], slots: tuple[Slot, ...] | None = None
    ) -> list[ValidationConflict]:
        conflicts: list[ValidationConflict] = []
        resource_slots: dict[tuple[str, str, int], list[str]] = defaultdict(list)
        walking_slots: dict[tuple[str, int], set[int]] = defaultdict(set)
        slot_index = (
            {(slot.day, slot.sequence): index for index, slot in enumerate(slots)} if slots else {}
        )

        for session in sessions:
            demand = session.demand
            if session.slot_index < 0 or (slots is not None and session.slot_index >= len(slots)):
                conflicts.append(
                    ValidationConflict(
                        code="session.slot_invalid",
                        level="hard",
                        message=f"课程 {demand.id} 引用了不存在的时段",
                        demand_ids=(demand.id,),
                    )
                )
                continue
            if session.slot_index not in demand.allowed_slot_indexes:
                conflicts.append(
                    ValidationConflict(
                        code="session.slot_not_allowed",
                        level="hard",
                        message=f"课程 {demand.id} 被安排到不可用时段",
                        demand_ids=(demand.id,),
                    )
                )
            if (
                demand.locked_slot_index is not None
                and session.slot_index != demand.locked_slot_index
            ):
                conflicts.append(
                    ValidationConflict(
                        code="session.lock_violated",
                        level="hard",
                        message=f"课程 {demand.id} 没有保留锁定时段",
                        demand_ids=(demand.id,),
                    )
                )
            resources = [
                ("teacher", demand.teacher_id),
                ("target", f"{demand.target_type}:{demand.target_id}"),
            ]
            resources.extend(("student", student_id) for student_id in demand.student_ids)
            if demand.room_id:
                resources.append(("room", demand.room_id))
            covered = [session.slot_index]
            if slots and demand.duration > 1:
                start = slots[session.slot_index]
                covered = [
                    slot_index[(start.day, start.sequence + offset)]
                    for offset in range(demand.duration)
                    if (start.day, start.sequence + offset) in slot_index
                ]
                if len(covered) != demand.duration:
                    conflicts.append(
                        ValidationConflict(
                            code="session.duration_overrun",
                            level="hard",
                            message=f"课程 {demand.id} 的连堂节次超出当天作息",
                            demand_ids=(demand.id,),
                        )
                    )
            if slots:
                start = slots[session.slot_index]
                invalid = (
                    demand.duration < 1
                    or (demand.duration == 1 and start.start_mode != "any")
                    or (demand.duration > 1 and start.start_mode not in {"any", "block_only"})
                )
                invalid = invalid or any(slots[i].profile_key != start.profile_key for i in covered)
                invalid = invalid or any(
                    slots[i].start_mode not in {"any", "continuation"} for i in covered[1:]
                )
                invalid = invalid or any(not slots[i].can_chain_next for i in covered[:-1])
                if demand.available_slot_indexes is not None:
                    invalid = invalid or any(
                        i not in demand.available_slot_indexes for i in covered
                    )
                if invalid:
                    conflicts.append(
                        ValidationConflict(
                            "session.boundary",
                            "hard",
                            "课程跨越禁止连接的边界或不可用节次",
                            (demand.id,),
                        )
                    )
            for resource_type, resource_id in resources:
                for physical_slot in covered:
                    resource_slots[(resource_type, resource_id, physical_slot)].append(demand.id)
            if demand.walking_group_id:
                walking_slots[(demand.walking_group_id, demand.occurrence)].add(session.slot_index)

        for (resource_type, resource_id, _), demand_ids in resource_slots.items():
            if len(demand_ids) > 1:
                conflicts.append(
                    ValidationConflict(
                        code=f"{resource_type}.double_booking",
                        level="hard",
                        message=f"{resource_type} {resource_id} 在同一时段被重复占用",
                        demand_ids=tuple(demand_ids),
                    )
                )
        for (walking_group_id, _), slot_indexes in walking_slots.items():
            if len(slot_indexes) > 1:
                conflicts.append(
                    ValidationConflict(
                        code="walking_group.not_synchronized",
                        level="hard",
                        message=f"同步走班组 {walking_group_id} 没有同时上课",
                        demand_ids=(),
                    )
                )
        return conflicts

    def validate_solution(
        self, problem: SolverInput, sessions: list[ScheduledSession]
    ) -> list[ValidationConflict]:
        conflicts = self.validate(sessions, problem.slots)
        expected = {d.id: d for d in problem.demands}
        counts = Counter(s.demand.id for s in sessions)
        for demand_id in set(expected) | set(counts):
            if counts[demand_id] != 1 or demand_id not in expected:
                conflicts.append(
                    ValidationConflict(
                        "requirement.coverage", "hard", "课程需求缺失、重复或多余", (demand_id,)
                    )
                )
        for session in sessions:
            original = expected.get(session.demand.id)
            valid_teacher = original and session.demand.teacher_id in (
                original.candidate_teacher_ids or (original.teacher_id,)
            )
            valid_room = original and session.demand.room_id in (
                original.candidate_room_ids or (original.room_id,)
            )
            if (
                not valid_teacher
                or not valid_room
                or original is None
                or replace(
                    original, teacher_id=session.demand.teacher_id, room_id=session.demand.room_id
                )
                != session.demand
            ):
                conflicts.append(
                    ValidationConflict(
                        "requirement.changed", "hard", "结果擅自修改输入需求", (session.demand.id,)
                    )
                )
        for teacher_id, capacity in problem.teacher_capacities:
            if (
                sum(s.demand.duration for s in sessions if s.demand.teacher_id == teacher_id)
                > capacity
            ):
                conflicts.append(
                    ValidationConflict("teacher.capacity", "hard", "教师周课时超过上限", ())
                )
        conflicts.extend(self.validate_teacher_limits(problem, sessions))
        for s in sessions:
            for kind, resource_id, unavailable_indexes in s.demand.resource_unavailable:
                chosen_id = s.demand.teacher_id if kind == "teacher" else s.demand.room_id
                start = (
                    problem.slots[s.slot_index] if 0 <= s.slot_index < len(problem.slots) else None
                )
                if (
                    start
                    and chosen_id == resource_id
                    and any(
                        problem.slots[i].day == start.day
                        and start.sequence
                        <= problem.slots[i].sequence
                        < start.sequence + s.demand.duration
                        for i in unavailable_indexes
                    )
                ):
                    conflicts.append(
                        ValidationConflict(
                            "resource.unavailable", "hard", "候选资源占用禁排时间", (s.demand.id,)
                        )
                    )
        if any(item.level == "hard" for item in conflicts):
            return conflicts
        by_id = {s.demand.id: s for s in sessions}
        by_requirement: dict[str, list[ScheduledSession]] = defaultdict(list)
        for s in sessions:
            by_requirement[s.demand.requirement_id].append(s)
        for group in by_requirement.values():
            group.sort(key=lambda s: s.demand.occurrence)
        slot_lookup = {f"{s.day}:{s.sequence}": i for i, s in enumerate(problem.slots)}
        slot_lookup.update({s.key: i for i, s in enumerate(problem.slots)})

        def coverage(s: ScheduledSession) -> set[tuple[int, int]]:
            slot = problem.slots[s.slot_index]
            return {(slot.day, slot.sequence + k) for k in range(s.demand.duration)}

        for rule in problem.rules:
            if not rule.enabled:
                continue
            ids = set(rule.parameters.get("requirement_ids", rule.scope.get("requirement_ids", [])))
            selected = [
                s
                for s in sessions
                if rule.id in s.demand.rule_ids
                or s.demand.requirement_id in ids
                or rule.scope.get("type") == "all"
                or s.demand.teacher_id in rule.scope.get("teacher_ids", [])
            ]
            p = rule.parameters
            violations = 0
            groups: dict[str, list[ScheduledSession]] = defaultdict(list)
            for s in selected:
                groups[s.demand.requirement_id].append(s)
            for g in groups.values():
                g.sort(key=lambda s: s.demand.occurrence)
            kind = rule.rule_type
            if kind in {"resource_unavailable", "fixed_activity"}:
                blocked = {
                    (problem.slots[slot_lookup[k]].day, problem.slots[slot_lookup[k]].sequence)
                    for k in p.get("slots", [])
                    if k in slot_lookup
                }
                violations = sum(bool(coverage(s) & blocked) for s in selected)
            elif kind == "fixed_time":
                target = slot_lookup.get(str(p.get("slot")))
                violations = sum(
                    s.slot_index != target
                    for s in selected
                    if s.demand.occurrence == int(p.get("occurrence", 0))
                )
            elif kind == "simultaneous":
                related = [
                    by_requirement.get(i, [])
                    for i in p.get("requirement_ids", rule.scope.get("requirement_ids", []))
                ]
                if related:
                    occurrences = {s.demand.occurrence for g in related for s in g}
                    for n in occurrences:
                        members = [
                            next((s for s in g if s.demand.occurrence == n), None) for g in related
                        ]
                        if (
                            any(s is None for s in members)
                            or len({(s.slot_index, s.demand.duration) for s in members if s}) > 1
                        ):
                            violations += 1
            elif kind == "not_simultaneous":
                for i, left in enumerate(selected):
                    violations += sum(
                        bool(coverage(left) & coverage(right))
                        for right in selected[i + 1 :]
                        if left.demand.requirement_id != right.demand.requirement_id
                    )
            elif kind == "daily_maximum":
                for group in groups.values():
                    daily: Counter[int] = Counter()
                    for s in group:
                        daily[problem.slots[s.slot_index].day] += s.demand.duration
                    violations += sum(max(0, n - int(p.get("maximum", 1))) for n in daily.values())
            elif kind == "minimum_distribution":
                violations = sum(
                    max(
                        0, int(p.get("days", 1)) - len({problem.slots[s.slot_index].day for s in g})
                    )
                    for g in groups.values()
                )
            elif kind == "precedence":
                n = int(p.get("occurrence", 0))
                preceding = next(
                    (
                        s
                        for s in by_requirement.get(str(p.get("before_requirement_id")), [])
                        if s.demand.occurrence == n
                    ),
                    None,
                )
                following = next(
                    (
                        s
                        for s in by_requirement.get(str(p.get("after_requirement_id")), [])
                        if s.demand.occurrence == n
                    ),
                    None,
                )
                if preceding is None or following is None:
                    violations = 1
                else:
                    before_slot, after_slot = (
                        problem.slots[preceding.slot_index],
                        problem.slots[following.slot_index],
                    )
                    violations = int(
                        (before_slot.day, before_slot.sequence + preceding.demand.duration)
                        > (after_slot.day, after_slot.sequence)
                    )
            elif kind == "consecutive":
                for group in groups.values():
                    if "block_length" in p:
                        violations += int(
                            Counter(s.demand.duration for s in group)
                            != Counter(
                                {
                                    int(p["block_length"]): int(p["block_occurrences_per_week"]),
                                    1: int(p["single_occurrences_per_week"]),
                                }
                            )
                        )
                    else:
                        chain = group[: int(p.get("duration", 2))]
                        if any(s.demand.duration > 1 for s in chain):
                            continue
                        for a, b in zip(chain, chain[1:], strict=False):
                            x, y = problem.slots[a.slot_index], problem.slots[b.slot_index]
                            violations += int(
                                x.day != y.day
                                or x.sequence + a.demand.duration != y.sequence
                                or not x.can_chain_next
                            )
            elif kind in {"teacher_continuity", "teacher_compactness"}:
                occupied: dict[tuple[str, int], set[int]] = defaultdict(set)
                for s in selected:
                    for day, seq in coverage(s):
                        occupied[(s.demand.teacher_id, day)].add(seq)
                for (_, _day), values in occupied.items():
                    if kind == "teacher_compactness":
                        violations += sum(
                            seq not in values for seq in range(min(values), max(values) + 1)
                        )
                    else:
                        maximum = int(p.get("maximum", 1))
                        violations += sum(
                            all(seq + k in values for k in range(maximum + 1)) for seq in values
                        )
            elif kind == "morning_preference":
                for s in selected:
                    violations += int(
                        any(
                            slot.segment not in {"morning", "early_study"}
                            if slot.segment
                            else slot.sequence > 4
                            for slot in problem.slots
                            if (slot.day, slot.sequence) in coverage(s)
                        )
                    )
            elif kind == "preserve_base_schedule":
                violations = sum(
                    s.demand.preferred_slot_index is not None
                    and s.slot_index != s.demand.preferred_slot_index
                    for s in selected
                )
            elif kind == "slot_preference":
                preferred = {str(value) for value in p.get("slots", [])}
                for session in selected:
                    slot = problem.slots[session.slot_index]
                    violations += int(
                        not preferred.intersection({slot.key, f"{slot.day}:{slot.sequence}"})
                    )
            else:
                conflicts.append(
                    ValidationConflict("rule.unsupported", "hard", f"不支持规则 {kind}", ())
                )
            if violations:
                conflicts.append(
                    ValidationConflict(
                        "rule." + kind,
                        rule.hardness,
                        f"规则 {rule.id} 违反 {violations} 次",
                        tuple(s.demand.id for s in selected),
                    )
                )
        for demand_id, s in by_id.items():
            bands = {
                band
                for slot in problem.slots
                if (slot.day, slot.sequence) in coverage(s)
                for band in slot.time_band_ids
            }
            for band, policy, _ in s.demand.time_preferences:
                if policy == "forbidden" and band in bands:
                    conflicts.append(
                        ValidationConflict(
                            "policy.forbidden", "hard", "课程占用禁止时段", (demand_id,)
                        )
                    )
        walking: dict[tuple[str, int], set[int]] = defaultdict(set)
        for s in sessions:
            if s.demand.walking_group_id:
                walking[(s.demand.walking_group_id, s.demand.occurrence)].add(s.demand.duration)
        if any(len(lengths) > 1 for lengths in walking.values()):
            conflicts.append(
                ValidationConflict("walking_group.duration", "hard", "同步走班结束时间不一致", ())
            )
        return conflicts

    def validate_teacher_limits(
        self, problem: SolverInput, sessions: list[ScheduledSession]
    ) -> list[ValidationConflict]:
        """Per-teacher limits taken from the teacher record, not from rules.

        Recomputed from the finished schedule so this stays independent of how
        the solver modelled the same limits.
        """
        conflicts: list[ValidationConflict] = []
        by_day_sequence = {
            (slot.day, slot.sequence): index for index, slot in enumerate(problem.slots)
        }

        def occupied(session: ScheduledSession) -> set[tuple[int, int]]:
            if not 0 <= session.slot_index < len(problem.slots):
                return set()
            start = problem.slots[session.slot_index]
            covered = {
                (start.day, start.sequence + offset)
                for offset in range(max(1, session.demand.duration))
            }
            return {item for item in covered if item in by_day_sequence}

        teaching: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
        for session in sessions:
            for day, sequence in occupied(session):
                teaching[session.demand.teacher_id][day].add(sequence)

        for teacher_id, maximum in problem.teacher_daily_maximums:
            for day, sequences in teaching.get(teacher_id, {}).items():
                if len(sequences) > maximum:
                    conflicts.append(
                        ValidationConflict(
                            "teacher.daily_maximum",
                            "hard",
                            f"教师 {teacher_id} 在星期 {day} 排课 {len(sequences)} 节，"
                            f"超过每日上限 {maximum}",
                            tuple(
                                s.demand.id
                                for s in sessions
                                if s.demand.teacher_id == teacher_id
                                and problem.slots[s.slot_index].day == day
                            ),
                        )
                    )
        for teacher_id, maximum in problem.teacher_consecutive_maximums:
            for day, sequences in teaching.get(teacher_id, {}).items():
                run = 0
                longest = 0
                previous: int | None = None
                for sequence in sorted(sequences):
                    run = run + 1 if previous is not None and sequence == previous + 1 else 1
                    longest = max(longest, run)
                    previous = sequence
                if longest > maximum:
                    conflicts.append(
                        ValidationConflict(
                            "teacher.consecutive_maximum",
                            "hard",
                            f"教师 {teacher_id} 在星期 {day} 连续授课 {longest} 节，"
                            f"超过连续上限 {maximum}",
                            tuple(
                                s.demand.id
                                for s in sessions
                                if s.demand.teacher_id == teacher_id
                                and problem.slots[s.slot_index].day == day
                            ),
                        )
                    )
        forbidden = set(problem.teacher_double_period_forbidden)
        if forbidden:
            for session in sessions:
                if session.demand.teacher_id in forbidden and session.demand.duration > 1:
                    conflicts.append(
                        ValidationConflict(
                            "teacher.double_period_forbidden",
                            "hard",
                            f"教师 {session.demand.teacher_id} 不允许承担连堂",
                            (session.demand.id,),
                        )
                    )
        preferred = {teacher_id: set(keys) for teacher_id, keys in problem.teacher_preferred_slots}
        for session in sessions:
            keys = preferred.get(session.demand.teacher_id)
            if not keys:
                continue
            placed = {f"{day}:{sequence}" for day, sequence in occupied(session)}
            if not placed & keys:
                conflicts.append(
                    ValidationConflict(
                        "teacher.preferred_slot",
                        "soft",
                        f"教师 {session.demand.teacher_id} 的课程未安排在偏好时段",
                        (session.demand.id,),
                    )
                )
        return conflicts
