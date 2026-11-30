from __future__ import annotations

from enum import StrEnum


class ScheduleState(StrEnum):
    EDITING = "editing"
    DRAFT = "draft"
    INCOMPLETE_DRAFT = "incomplete_draft"
    PENDING_VALIDATION = "pending_validation"
    PUBLISHED = "published"
    RETIRED = "retired"
    ARCHIVED = "archived"


ALLOWED_TRANSITIONS: dict[ScheduleState, frozenset[ScheduleState]] = {
    ScheduleState.EDITING: frozenset(
        {ScheduleState.DRAFT, ScheduleState.INCOMPLETE_DRAFT}
    ),
    ScheduleState.DRAFT: frozenset(
        {ScheduleState.EDITING, ScheduleState.PENDING_VALIDATION, ScheduleState.ARCHIVED}
    ),
    ScheduleState.INCOMPLETE_DRAFT: frozenset(
        {ScheduleState.EDITING, ScheduleState.DRAFT, ScheduleState.ARCHIVED}
    ),
    ScheduleState.PENDING_VALIDATION: frozenset(
        {ScheduleState.DRAFT, ScheduleState.PUBLISHED}
    ),
    ScheduleState.PUBLISHED: frozenset({ScheduleState.RETIRED}),
    ScheduleState.RETIRED: frozenset({ScheduleState.ARCHIVED}),
    ScheduleState.ARCHIVED: frozenset(),
}


def ensure_transition(current: str, target: str) -> None:
    source = ScheduleState(current)
    destination = ScheduleState(target)
    if destination not in ALLOWED_TRANSITIONS[source]:
        raise ValueError(f"课表状态不能从 {source.value} 变更为 {destination.value}")

