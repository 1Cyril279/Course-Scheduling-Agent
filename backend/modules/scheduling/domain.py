from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class SessionDemand:
    id: str
    requirement_id: str
    occurrence: int
    teacher_id: str
    target_type: str
    target_id: str
    student_ids: frozenset[str]
    room_id: str | None
    room_type: str | None
    duration: int
    walking_group_id: str | None
    allowed_slot_indexes: tuple[int, ...]
    locked_slot_index: int | None = None
    preferred_slot_index: int | None = None
    rule_ids: frozenset[str] = frozenset()
    candidate_teacher_ids: tuple[str, ...] = ()
    candidate_room_ids: tuple[str, ...] = ()
    resource_unavailable: tuple[tuple[str, str, tuple[int, ...]], ...] = ()
    importance_rank: int = 1
    available_slot_indexes: tuple[int, ...] | None = None
    importance_weight: int = 1
    time_preferences: tuple[tuple[str, str, int], ...] = ()
    diagnostic_sources: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class CompositeSessionDemand:
    walking_group_id: str
    occurrence: int
    members: tuple[SessionDemand, ...]


@dataclass(frozen=True, slots=True)
class ScheduledSession:
    demand: SessionDemand
    slot_index: int


@dataclass(frozen=True, slots=True)
class FailureExplanation:
    code: str
    title: str
    direct_reason: str
    limitations: tuple[str, ...]
    remediations: tuple[str, ...]
    related_entities: tuple[dict[str, Any], ...] = ()


@dataclass(slots=True)
class ScheduleSolution:
    status: str
    sessions: list[ScheduledSession] = field(default_factory=list)
    score: int = 0
    failures: list[FailureExplanation] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return self.status in {"feasible", "optimal"}
