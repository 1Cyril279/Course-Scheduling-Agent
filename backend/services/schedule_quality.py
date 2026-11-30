"""Schedule quality metrics evaluated against the version's actual assignments."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from backend.infrastructure.models import Period, ScheduleEntry, ScheduleSnapshot, Teacher


def measure_quality(
    entries: list[ScheduleEntry],
    periods: list[Period],
    teachers: list[Teacher],
    snapshot: ScheduleSnapshot,
) -> dict[str, Any]:
    from backend.services.scheduling import lesson_durations
    from backend.services.timetable import period_coverage

    requirements = {str(item["id"]): item for item in snapshot.payload.get("requirements", [])}
    expected: dict[tuple[str, int], int] = {}
    for requirement_id, row in requirements.items():
        pattern = row.get("session_pattern")
        durations = (
            [int(pattern["block_length"])] * int(pattern["block_occurrences_per_week"])
            + [1] * int(pattern["single_occurrences_per_week"])
            if pattern
            else lesson_durations(row)
        )
        expected.update({(requirement_id, i): length for i, length in enumerate(durations)})
    actual = {(entry.requirement_id, entry.occurrence): entry.duration for entry in entries}
    complete = set(expected) & set(actual)
    matched = {key for key in complete if expected[key] == actual[key]}

    slots = {(int(row["day"]), str(row["id"])): row for row in snapshot.payload.get("slots", [])}
    sequences: dict[int, set[int]] = defaultdict(set)
    for (day, _), row in slots.items():
        sequences[day].add(int(row["sequence"]))
    period_by_id = {period.id: period.sequence for period in periods}
    teacher_prefs: dict[str, set[str]] = {}
    for teacher in teachers:
        keys = set()
        for key in teacher.preferred_slots or []:
            day_text, separator, period = key.partition(":")
            if separator:
                keys.add(f"{day_text}:{period_by_id.get(period, period)}")
        teacher_prefs[teacher.id] = keys
    occupied: dict[tuple[str, int], set[int]] = defaultdict(set)
    teacher_total = teacher_met = course_total = course_met = 0
    for entry in entries:
        covered = [
            slots[(entry.day, pid)]
            for pid in period_coverage(periods, entry.period_id, entry.duration)
            if (entry.day, pid) in slots
        ]
        occupied[(entry.teacher_id, entry.day)].update(int(row["sequence"]) for row in covered)
        preferred = teacher_prefs.get(entry.teacher_id, set())
        if preferred:
            teacher_total += 1
            teacher_met += any(str(row["key"]) in preferred for row in covered)
        bands = {str(band) for row in covered for band in row.get("time_band_ids", [])}
        for band, preference in (
            requirements.get(entry.requirement_id, {})
            .get(
                "time_preferences",
                {},
            )
            .items()
        ):
            policy = preference.get("policy") if isinstance(preference, dict) else preference
            if policy in {"preferred", "avoid"}:
                course_total += 1
                course_met += (str(band) in bands) == (policy == "preferred")
    gaps = sum(
        sum(
            min(assigned) < slot < max(assigned) and slot not in assigned for slot in sequences[day]
        )
        for (_, day), assigned in occupied.items()
        if assigned
    )
    return {
        "scheduled_occurrences": len(matched),
        "expected_occurrences": len(expected),
        "scheduled_periods": sum(actual[key] for key in matched),
        "expected_periods": sum(expected.values()),
        "teacher_preference": {"met": teacher_met, "total": teacher_total} if slots else None,
        "course_preference": {"met": course_met, "total": course_total} if slots else None,
        "teacher_gaps": gaps if slots else None,
    }
