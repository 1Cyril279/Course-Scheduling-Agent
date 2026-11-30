"""Reviewed soft policy overrides stored in a replan snapshot, never in rosters."""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    RuleRecord,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
)
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.shared.errors import DomainError


def preference_changes(db: Session, plan: SchedulePlan) -> dict[str, Any]:
    inherited: dict[str, Any] = {}
    if plan.base_version_id:
        version = db.get(ScheduleVersion, plan.base_version_id)
        snapshot = (
            db.get(ScheduleSnapshot, version.snapshot_id)
            if version and version.snapshot_id
            else None
        )
        if snapshot:
            inherited = copy.deepcopy(snapshot.payload.get("preference_changes") or {})
    incoming = plan.scope.get("preference_changes") or {}
    result: dict[str, Any] = {}
    for section, key in (("courses", "requirement_id"), ("rules", "rule_id")):
        rows = {str(row[key]): row for row in inherited.get(section, [])}
        for row in incoming.get(section, []):
            rows[str(row[key])] = copy.deepcopy(row)
        result[section] = list(rows.values())
    return result


def override_rules(db: Session, plan: SchedulePlan, rules: list[RuleRecord]) -> list[RuleRecord]:
    changes = {row["rule_id"]: row for row in preference_changes(db, plan)["rules"]}
    available = {rule.id for rule in rules}
    if set(changes) - available:
        raise DomainError("ai.preference_reference", "软规则不存在或已失效，请重新检查", status=409)
    result = []
    for rule in rules:
        change = changes.get(rule.id)
        if change is None:
            result.append(rule)
            continue
        if rule.hardness != "soft":
            raise DomainError("ai.hard_rule_immutable", "软偏好调整不能修改硬规则", status=409)
        parameters = {**rule.parameters, **dict(change.get("parameters") or {})}
        candidate = RuleDefinition(
            id=rule.id,
            rule_type=rule.rule_type,
            schema_version=rule.schema_version,
            scope=rule.scope,
            hardness="soft",
            weight_level=rule.weight_level,
            parameters=parameters,
        )
        errors = RuleRegistry.default().validate(candidate)
        if errors:
            raise DomainError("ai.preference_invalid", "软规则参数无效", detail="；".join(errors))
        if change.get("enabled", True):
            # Transient copies keep ORM master rows and previously published versions intact.
            values = {
                column.name: copy.deepcopy(getattr(rule, column.name))
                for column in RuleRecord.__table__.columns
            }
            values["parameters"] = parameters
            result.append(RuleRecord(**values))
    return result


def apply_preference_overrides(db: Session, plan: SchedulePlan, payload: dict[str, Any]) -> None:
    changes = preference_changes(db, plan)
    rows = {row["requirement_id"]: row for row in changes["courses"]}
    requirements = {row["id"]: row for row in payload["requirements"]}
    if set(rows) - set(requirements):
        raise DomainError("ai.preference_reference", "偏好课程不在此次重排范围内", status=409)
    bands = {str(key) for slot in payload["slots"] for key in slot.get("time_band_ids", [])}
    for requirement_id, change in rows.items():
        requirement = requirements[requirement_id]
        preferences = dict(requirement.get("time_preferences") or {})
        for band, value in dict(change.get("time_preferences") or {}).items():
            policy = value.get("policy") if isinstance(value, dict) else value
            prior = preferences.get(band)
            old_policy = prior.get("policy") if isinstance(prior, dict) else prior
            if str(band) not in bands or policy not in {"preferred", "avoid", "neutral"}:
                raise DomainError("ai.preference_invalid", "请选择已有时间组及有效软偏好")
            if old_policy == "forbidden":
                raise DomainError(
                    "ai.hard_rule_immutable", "软偏好调整不能撤销禁止时段", status=409
                )
            priority = value.get("priority", 5) if isinstance(value, dict) else 5
            if not isinstance(priority, int) or not 1 <= priority <= 5:
                raise DomainError("ai.preference_invalid", "软偏好优先级必须为 1 至 5")
            preferences[band] = {"policy": policy, "priority": priority}
        requirement["time_preferences"] = preferences
    payload["preference_changes"] = changes
