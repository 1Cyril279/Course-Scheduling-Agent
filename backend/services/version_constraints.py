"""Adapt persisted entries to the independent teacher constraint validator."""

from __future__ import annotations

from typing import Any

from backend.infrastructure.models import Period, ScheduleEntry, Teacher
from backend.modules.academic.domain import Slot
from backend.modules.scheduling.domain import ScheduledSession, SessionDemand
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator


def teacher_issues(
    entries: list[ScheduleEntry], periods: list[Period], teachers: list[Teacher]
) -> list[dict[str, Any]]:
    by_period = {period.id: period for period in periods}
    keys = sorted(
        {
            (entry.day, by_period[entry.period_id].sequence + offset)
            for entry in entries
            if entry.period_id in by_period
            for offset in range(entry.duration)
        }
    )
    slots = tuple(Slot(day, str(sequence), sequence) for day, sequence in keys)
    indexes = {key: index for index, key in enumerate(keys)}
    sessions = []
    for entry in entries:
        period = by_period.get(entry.period_id)
        if period is None:
            continue
        demand = SessionDemand(
            id=entry.id,
            requirement_id=entry.requirement_id,
            occurrence=entry.occurrence,
            teacher_id=entry.teacher_id,
            target_type=entry.target_type,
            target_id=entry.target_id,
            student_ids=frozenset(),
            room_id=entry.room_id,
            room_type=None,
            duration=entry.duration,
            walking_group_id=None,
            allowed_slot_indexes=tuple(range(len(slots))),
        )
        sessions.append(ScheduledSession(demand, indexes[entry.day, period.sequence]))
    preferences = []
    for teacher in teachers:
        normalized = []
        for key in teacher.preferred_slots or []:
            day, separator, period_key = key.partition(":")
            if separator:
                period = by_period.get(period_key)
                normalized.append(f"{day}:{period.sequence}" if period else key)
        if normalized:
            preferences.append((teacher.id, tuple(normalized)))
    problem = SolverInput(
        slots=slots,
        demands=tuple(s.demand for s in sessions),
        rules=(),
        teacher_daily_maximums=tuple(
            (t.id, t.max_daily_periods) for t in teachers if t.max_daily_periods is not None
        ),
        teacher_consecutive_maximums=tuple(
            (t.id, t.max_consecutive_periods)
            for t in teachers
            if t.max_consecutive_periods is not None
        ),
        teacher_double_period_forbidden=tuple(
            t.id for t in teachers if t.allow_double_period is False
        ),
        teacher_preferred_slots=tuple(preferences),
    )
    findings = ScheduleValidator().validate_teacher_limits(problem, sessions)
    names = {teacher.id: teacher.name for teacher in teachers}
    entry_teachers = {entry.id: entry.teacher_id for entry in entries}

    def finding_teacher(ids: tuple[str, ...]) -> str:
        return next((entry_teachers[key] for key in ids if key in entry_teachers), "")

    issues = [
        {
            "code": finding.code,
            "level": "error" if finding.level == "hard" else "warning",
            "title": "教师授课限制未满足" if finding.level == "hard" else "教师时段偏好未满足",
            "detail": finding.message.replace(
                finding_teacher(finding.demand_ids),
                names.get(finding_teacher(finding.demand_ids), "教师"),
            )
            if finding.demand_ids
            else finding.message,
            "related_entities": [
                {"type": "teacher", "id": finding_teacher(finding.demand_ids)},
                *[{"type": "schedule_entry", "id": key} for key in finding.demand_ids],
            ],
            "remediation": ["调整课程位置或重新排课"],
            "penalty": 1 if finding.level == "soft" else 0,
        }
        for finding in findings
    ]
    for teacher in teachers:
        assigned = [entry for entry in entries if entry.teacher_id == teacher.id]
        load = sum(entry.duration for entry in assigned)
        if teacher.weekly_capacity is not None and load > teacher.weekly_capacity:
            issues.append(
                {
                    "code": "teacher.capacity",
                    "level": "error",
                    "title": "教师周课时超过上限",
                    "detail": (
                        f"{teacher.name} 应排 {load} 节，上限为 {teacher.weekly_capacity} 节。"
                    ),
                    "related_entities": [
                        {"type": "schedule_entry", "id": entry.id} for entry in assigned
                    ],
                    "remediation": ["核实课程需求或调整课程任课安排"],
                }
            )
    return issues
