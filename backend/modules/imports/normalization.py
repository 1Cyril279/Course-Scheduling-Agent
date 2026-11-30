"""Deterministic normalization of roster field values.

Slot notation: the school writes times as ``周二-4``. The internal key is
``"{day}:{sequence}"`` where day is zero-based with Monday as 0 and sequence
counts the schedulable blocks of that day's bell schedule (so 早自习 is
sequence 1 and 上午第1节 is sequence 2). The number after the dash counts only
``kind == "lesson"`` periods, matching how the roster was authored: ``周二-1``
is 上午第1节 and ``周二-4`` is 上午第4节. A value that does not resolve inside
the term's bell schedule is reported, never silently dropped.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.modules.ai_intake.semantic import SUBJECT_ALIASES, subject_identity

CANONICAL_SUBJECT_CODES = frozenset(code for code, _ in SUBJECT_ALIASES.values())
SUBJECT_NAME_BY_CODE = {code: name for code, name in SUBJECT_ALIASES.values()}

_DAY_DIGITS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_DAY_NUMERALS = {"1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}

_SLOT_PATTERN = re.compile(
    r"^\s*(?:周|星期|礼拜)?\s*([一二三四五六日天1-7])\s*[-–—:：\s]?\s*(?:第)?\s*(\d{1,2})\s*节?\s*$"
)
_INTERNAL_SLOT_PATTERN = re.compile(r"^\s*(\d{1,2})\s*[:：]\s*(\d{1,2})\s*$")

BOOLEAN_TRUE = frozenset({"1", "是", "true", "t", "y", "yes", "允许", "√", "✓"})
BOOLEAN_FALSE = frozenset({"0", "否", "false", "f", "n", "no", "不允许", "×", "✗"})

SLOT_UNKNOWN_DAY = "slot.unknown_day"
SLOT_INVALID_FORMAT = "slot.invalid_format"
SLOT_OUT_OF_RANGE = "slot.out_of_range"
SLOT_UNKNOWN_PERIOD = "slot.unknown_period"


@dataclass(frozen=True, slots=True)
class SlotReference:
    day: int
    lesson_index: int


@dataclass(frozen=True, slots=True)
class SlotResolution:
    # raw value -> internal slot key
    resolved: dict[str, str] = field(default_factory=dict)
    # raw value -> reason code
    unresolved: dict[str, str] = field(default_factory=dict)

    @property
    def keys(self) -> list[str]:
        return list(self.resolved.values())


def is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    return False


def split_list(value: Any) -> list[str]:
    """Split a list field that may arrive as text or as a real JSON array."""
    if is_blank(value):
        return []
    if isinstance(value, (list, tuple, set)):
        parts: list[str] = []
        for item in value:
            parts.extend(split_list(item))
        return parts
    text = str(value).strip()
    return [part.strip() for part in re.split(r"[;；,，、]", text) if part.strip()]


def parse_boolean(value: Any) -> bool | None:
    """None means the value was not a recognized boolean."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in BOOLEAN_TRUE:
        return True
    if text in BOOLEAN_FALSE:
        return False
    return None


def parse_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value).strip()
    if not text or not re.fullmatch(r"\d+", text):
        return None
    return int(text)


def subject_code(value: Any) -> tuple[str | None, str]:
    """Return the canonical code and display name; code is None when unknown."""
    if is_blank(value):
        return None, ""
    text = str(value).strip()
    # Accept an already-canonical code, which is what AI datasets and exports use.
    upper = text.upper()
    if upper in CANONICAL_SUBJECT_CODES:
        return upper, SUBJECT_NAME_BY_CODE.get(upper, text)
    code, name = subject_identity(text)
    if code.startswith("AI-") or code not in CANONICAL_SUBJECT_CODES:
        return None, name or text
    return code, name


def parse_slot_reference(value: str) -> SlotReference | None:
    match = _SLOT_PATTERN.match(value)
    if match is None:
        return None
    day_token, lesson_token = match.groups()
    day = _DAY_DIGITS.get(day_token)
    if day is None:
        day = _DAY_NUMERALS.get(day_token)
    if day is None:
        return None
    return SlotReference(day=day, lesson_index=int(lesson_token))


def _attr(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def lesson_periods_by_day(slots: Sequence[Any]) -> dict[int, list[Any]]:
    """Schedulable teaching periods per day, ordered by sequence.

    早自习 and breaks are excluded: the roster numbers only real lessons. Each
    item may be a schedule slot mapping or any object exposing the same fields.
    """
    grouped: dict[int, list[Any]] = {}
    for slot in slots:
        if not _attr(slot, "schedulable", True):
            continue
        if str(_attr(slot, "kind", "lesson")) != "lesson":
            continue
        grouped.setdefault(int(_attr(slot, "day", 0)), []).append(slot)
    for items in grouped.values():
        items.sort(key=lambda item: int(_attr(item, "sequence", 0)))
    return grouped


def resolve_slots(values: Sequence[Any], slots: Sequence[Any]) -> SlotResolution:
    """Resolve roster slot values to internal keys against the term's schedule."""
    by_day = lesson_periods_by_day(slots)
    # Accept keys already in the internal form, so re-importing an export works.
    internal: dict[tuple[int, int], str] = {}
    for slot in slots:
        if _attr(slot, "sequence") is None:
            continue
        day = int(_attr(slot, "day", 0))
        sequence = int(_attr(slot, "sequence", 0))
        internal[(day, sequence)] = f"{day}:{sequence}"
    resolved: dict[str, str] = {}
    unresolved: dict[str, str] = {}
    for raw in values:
        if is_blank(raw):
            continue
        text = str(raw).strip()
        existing = _INTERNAL_SLOT_PATTERN.match(text)
        if existing is not None:
            key = (int(existing.group(1)), int(existing.group(2)))
            if key in internal:
                resolved[text] = internal[key]
            else:
                unresolved[text] = SLOT_UNKNOWN_PERIOD
            continue
        reference = parse_slot_reference(text)
        if reference is None:
            unresolved[text] = (
                SLOT_UNKNOWN_DAY if _looks_like_day(text) else SLOT_INVALID_FORMAT
            )
            continue
        day_periods = by_day.get(reference.day, [])
        if not day_periods:
            unresolved[text] = SLOT_UNKNOWN_DAY
            continue
        if reference.lesson_index < 1 or reference.lesson_index > len(day_periods):
            unresolved[text] = SLOT_OUT_OF_RANGE
            continue
        period = day_periods[reference.lesson_index - 1]
        resolved[text] = f"{reference.day}:{int(_attr(period, 'sequence', 0))}"
    return SlotResolution(resolved=resolved, unresolved=unresolved)


def _looks_like_day(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    head = stripped[0]
    return head in {"周", "星", "礼"} or head in _DAY_DIGITS
