from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from backend.modules.rules.domain import RuleDefinition, RuleRegistry

EXPECTED_RULE_TYPES = {
    "slot_preference",
    "resource_unavailable",
    "fixed_time",
    "fixed_activity",
    "simultaneous",
    "not_simultaneous",
    "consecutive",
    "daily_maximum",
    "minimum_distribution",
    "precedence",
    "teacher_continuity",
    "teacher_compactness",
    "morning_preference",
    "preserve_base_schedule",
}


def test_rule_catalog_matches_registered_handlers(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, _ = authenticated_client
    response = client.get("/api/v1/rule-catalog")
    assert response.status_code == 200
    items = response.json()
    assert {item["rule_type"] for item in items} == EXPECTED_RULE_TYPES
    assert all(item["label"] and item["category"] for item in items)
    assert all(item["description"] and item["scope_modes"] for item in items)
    assert all(item["default_hardness"] in item["allowed_hardness"] for item in items)
    assert all(1 <= item["default_weight"] <= 5 for item in items)


def test_all_catalog_templates_have_valid_minimal_payloads() -> None:
    samples: dict[str, tuple[dict[str, object], dict[str, object]]] = {
        "resource_unavailable": (
            {"type": "teacher", "teacher_ids": ["teacher-1"]},
            {"slots": ["0:1"]},
        ),
        "fixed_time": (
            {"type": "requirement", "requirement_ids": ["requirement-1"]},
            {"slot": "0:1", "occurrence": 0},
        ),
        "fixed_activity": (
            {"type": "class", "target_ids": ["class-1"]},
            {
                "name": "美术集训",
                "slots": ["4:6", "4:7", "4:8"],
                "display_mode": "visible",
            },
        ),
        "simultaneous": (
            {"type": "all"},
            {"requirement_ids": ["requirement-1", "requirement-2"]},
        ),
        "not_simultaneous": (
            {"type": "all"},
            {"requirement_ids": ["requirement-1", "requirement-2"]},
        ),
        "consecutive": (
            {"type": "requirement", "requirement_ids": ["requirement-1"]},
            {
                "block_length": 2,
                "block_occurrences_per_week": 2,
                "single_occurrences_per_week": 1,
            },
        ),
        "daily_maximum": (
            {"type": "requirement", "requirement_ids": ["requirement-1"]},
            {"maximum": 1},
        ),
        "minimum_distribution": (
            {"type": "requirement", "requirement_ids": ["requirement-1"]},
            {"days": 3},
        ),
        "precedence": (
            {"type": "all"},
            {
                "before_requirement_id": "requirement-1",
                "after_requirement_id": "requirement-2",
            },
        ),
        "teacher_continuity": (
            {"type": "teacher", "teacher_ids": ["teacher-1"]},
            {"maximum": 3},
        ),
        "teacher_compactness": (
            {"type": "teacher", "teacher_ids": ["teacher-1"]},
            {},
        ),
        "morning_preference": ({"type": "all"}, {}),
        "slot_preference": (
            {"type": "requirement", "requirement_ids": ["requirement-1"]},
            {"slots": ["0:1", "1:1"]},
        ),
        "preserve_base_schedule": ({"type": "all"}, {}),
    }
    registry = RuleRegistry.default()
    for item in registry.catalog():
        scope, parameters = samples[item["rule_type"]]
        definition = RuleDefinition(
            id=f"test-{item['rule_type']}",
            rule_type=item["rule_type"],
            schema_version=item["schema_version"],
            scope=scope,
            hardness=item["default_hardness"],
            weight_level=item["default_weight"],
            parameters=parameters,
            enabled=True,
            effective_from=date(2026, 9, 1),
            effective_to=date(2027, 1, 31),
        )
        assert registry.validate(definition) == [], item["rule_type"]


def test_legacy_consecutive_rule_remains_valid() -> None:
    definition = RuleDefinition(
        id="legacy-consecutive",
        rule_type="consecutive",
        schema_version=1,
        scope={"type": "requirement", "requirement_ids": ["requirement-1"]},
        hardness="hard",
        weight_level=5,
        parameters={"duration": 2},
    )

    assert RuleRegistry.default().validate(definition) == []
