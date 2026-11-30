from __future__ import annotations

from datetime import date

import pytest

from backend.modules.academic.domain import EffectiveDateRange
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.modules.timetable.domain import ensure_transition


def test_effective_date_ranges_are_inclusive() -> None:
    first = EffectiveDateRange(date(2026, 9, 1), date(2026, 10, 1))
    touching = EffectiveDateRange(date(2026, 10, 1), date(2026, 10, 31))
    later = EffectiveDateRange(date(2026, 11, 1), date(2027, 1, 31))

    assert first.overlaps(touching)
    assert not first.overlaps(later)


def test_invalid_effective_date_range_is_rejected() -> None:
    with pytest.raises(ValueError, match="结束日期"):
        EffectiveDateRange(date(2026, 10, 2), date(2026, 10, 1))


def test_rule_registry_enforces_versioned_contract() -> None:
    registry = RuleRegistry.default()
    invalid = RuleDefinition(
        id="rule-1",
        rule_type="resource_unavailable",
        schema_version=1,
        scope={"type": "teacher"},
        hardness="hard",
        weight_level=3,
        parameters={},
    )
    valid = RuleDefinition(
        id="rule-2",
        rule_type="resource_unavailable",
        schema_version=1,
        scope={"type": "teacher"},
        hardness="hard",
        weight_level=3,
        parameters={"slots": ["0:1"]},
    )

    assert registry.validate(invalid) == ["缺少规则参数：slots"]
    assert registry.validate(valid) == []


def test_schedule_state_machine_blocks_published_edits() -> None:
    ensure_transition("draft", "pending_validation")
    ensure_transition("pending_validation", "published")
    with pytest.raises(ValueError, match="不能"):
        ensure_transition("published", "editing")
