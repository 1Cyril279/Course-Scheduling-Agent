from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class EffectiveDateRange:
    starts_on: date
    ends_on: date

    def __post_init__(self) -> None:
        if self.ends_on < self.starts_on:
            raise ValueError("生效结束日期不能早于开始日期")

    def overlaps(self, other: EffectiveDateRange) -> bool:
        return self.starts_on <= other.ends_on and other.starts_on <= self.ends_on


@dataclass(frozen=True, slots=True)
class Slot:
    day: int
    period_id: str
    sequence: int
    profile_key: str = "legacy"
    segment: str = ""
    start_mode: str = "any"
    can_chain_next: bool = True
    time_band_ids: frozenset[str] = frozenset()

    @property
    def key(self) -> str:
        return f"{self.day}:{self.period_id}"
