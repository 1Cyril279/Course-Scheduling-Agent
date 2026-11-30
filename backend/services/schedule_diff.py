"""Compare visible assignments independently of their solver occurrence numbers."""

from collections import defaultdict
from typing import Any

from backend.infrastructure.models import ScheduleEntry, ScheduleSnapshot

POSITION_FIELDS = ("day", "period_id", "teacher_id", "room_id")
ASSIGNMENT_FIELDS = (*POSITION_FIELDS, "target_type", "target_id", "duration", "walking_group_id")


def _position(entry: ScheduleEntry | None) -> dict[str, Any] | None:
    return {name: getattr(entry, name) for name in POSITION_FIELDS} if entry else None


def _assignments(
    entries: list[ScheduleEntry],
) -> dict[tuple[Any, ...], list[ScheduleEntry]]:
    grouped: dict[tuple[Any, ...], list[ScheduleEntry]] = defaultdict(list)
    for entry in sorted(entries, key=lambda item: item.occurrence):
        signature = tuple(getattr(entry, name) for name in ASSIGNMENT_FIELDS)
        grouped[(entry.requirement_id, *signature)].append(entry)
    return grouped


def compare_assignments(
    left: list[ScheduleEntry],
    right: list[ScheduleEntry],
) -> dict[str, Any]:
    before_by_occurrence = {(entry.requirement_id, entry.occurrence): entry for entry in left}
    after_by_occurrence = {(entry.requirement_id, entry.occurrence): entry for entry in right}
    changes = []
    for requirement_id, occurrence in sorted(
        before_by_occurrence.keys() | after_by_occurrence.keys()
    ):
        key = (requirement_id, occurrence)
        before = _position(before_by_occurrence.get(key))
        after = _position(after_by_occurrence.get(key))
        if before != after:
            changes.append(
                {
                    "requirement_id": requirement_id,
                    "occurrence": occurrence,
                    "before": before,
                    "after": after,
                }
            )

    before_by_assignment = _assignments(left)
    after_by_assignment = _assignments(right)
    actual: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for key in before_by_assignment.keys() | after_by_assignment.keys():
        before_rows = before_by_assignment.get(key, [])
        after_rows = after_by_assignment.get(key, [])
        unchanged = min(len(before_rows), len(after_rows))
        if len(before_rows) == len(after_rows):
            continue
        group = actual.setdefault(key[0], {"before": [], "after": []})
        for side, rows in (("before", before_rows), ("after", after_rows)):
            group[side].extend(
                {
                    "occurrence": entry.occurrence,
                    **{field: getattr(entry, field) for field in ASSIGNMENT_FIELDS},
                }
                for entry in rows[unchanged:]
            )
    actual_changes = []
    for requirement_id, group in sorted(actual.items()):
        for positions in group.values():
            positions.sort(key=lambda row: (row["day"], row["period_id"], row["occurrence"]))
        actual_changes.append({"requirement_id": requirement_id, **group})

    moved = sum(min(len(group["before"]), len(group["after"])) for group in actual.values())
    added = sum(max(0, len(group["after"]) - len(group["before"])) for group in actual.values())
    removed = sum(max(0, len(group["before"]) - len(group["after"])) for group in actual.values())
    return {
        "changes": changes,
        "count": len(changes),
        "actual_changes": actual_changes,
        "actual_count": moved + added + removed,
        "actual_moved": moved,
        "actual_added": added,
        "actual_removed": removed,
    }


def snapshot_roster(
    snapshot: ScheduleSnapshot | None,
    requirement_ids: set[str],
) -> set[str] | None:
    if not requirement_ids:
        return set()
    rows = {
        row["id"]: row
        for row in (snapshot.payload.get("requirements", []) if snapshot else [])
        if row.get("id") in requirement_ids
    }
    students: set[str] = set()
    for requirement_id in requirement_ids:
        row = rows.get(requirement_id, {})
        members = row.get("student_ids")
        if (
            not isinstance(members, list)
            or not members
            or not all(isinstance(student_id, str) and student_id for student_id in members)
        ):
            return None
        unique = set(members)
        declared = row.get("declared_student_count")
        if type(declared) is int and declared > 0 and len(unique) != declared:
            return None
        students.update(unique)
    return students
