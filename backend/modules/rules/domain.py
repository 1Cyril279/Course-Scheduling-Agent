from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class RuleDefinition:
    id: str
    rule_type: str
    schema_version: int
    scope: dict[str, Any]
    hardness: str
    weight_level: int
    parameters: dict[str, Any]
    enabled: bool = True
    effective_from: date | None = None
    effective_to: date | None = None


@dataclass(frozen=True, slots=True)
class RuleIssue:
    level: str
    code: str
    title: str
    detail: str
    related_entities: tuple[dict[str, Any], ...] = ()
    remediation: tuple[str, ...] = ()


class ScheduleView(Protocol):
    def entries(self) -> list[dict[str, Any]]: ...


class RuleHandler(ABC):
    rule_type: str
    schema_version = 1
    label: str
    category: str
    description: str
    default_hardness = "hard"
    allowed_hardness: tuple[str, ...] = ("hard", "soft")
    default_weight = 3
    scope_modes: tuple[str, ...] = ("all", "grade", "requirement")
    form_fields: tuple[dict[str, Any], ...] = ()

    @abstractmethod
    def config_schema(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def validate_config(self, rule: RuleDefinition) -> list[str]:
        raise NotImplementedError

    def precheck(self, rule: RuleDefinition, context: dict[str, Any]) -> list[RuleIssue]:
        return []

    @abstractmethod
    def compile_to_solver(self, rule: RuleDefinition) -> dict[str, Any]:
        raise NotImplementedError

    def evaluate_schedule(self, rule: RuleDefinition, schedule: ScheduleView) -> list[RuleIssue]:
        return []

    def explain_violation(self, issue: RuleIssue) -> str:
        return issue.detail

    def catalog_item(self) -> dict[str, Any]:
        return {
            "rule_type": self.rule_type,
            "schema_version": self.schema_version,
            "label": self.label,
            "category": self.category,
            "description": self.description,
            "default_hardness": self.default_hardness,
            "allowed_hardness": list(self.allowed_hardness),
            "default_weight": self.default_weight,
            "scope_modes": list(self.scope_modes),
            "fields": [dict(item) for item in self.form_fields],
        }


class StructuredRuleHandler(RuleHandler):
    required_parameters: tuple[str, ...] = ()
    positive_integer_parameters: tuple[str, ...] = ()
    string_parameters: tuple[str, ...] = ()
    string_list_parameters: tuple[str, ...] = ()

    def config_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "required": list(self.required_parameters),
            "properties": {key: {} for key in self.required_parameters},
            "additionalProperties": True,
        }

    def validate_config(self, rule: RuleDefinition) -> list[str]:
        errors: list[str] = []
        if rule.hardness not in self.allowed_hardness:
            errors.append(f"{self.rule_type} 支持的硬软属性为 {self.allowed_hardness}")
        if not 1 <= rule.weight_level <= 5:
            errors.append("weight_level 必须在 1 到 5 之间")
        for parameter in self.required_parameters:
            if parameter not in rule.parameters:
                errors.append(f"缺少规则参数：{parameter}")
        for parameter in self.positive_integer_parameters:
            value = rule.parameters.get(parameter)
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 1
            ):
                errors.append(f"{parameter} 必须为正整数")
        for parameter in self.string_parameters:
            value = rule.parameters.get(parameter)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                errors.append(f"{parameter} 必须为非空字符串")
        for parameter in self.string_list_parameters:
            value = rule.parameters.get(parameter)
            if value is not None and (
                not isinstance(value, list)
                or not all(isinstance(item, str) and item for item in value)
            ):
                errors.append(f"{parameter} 必须为字符串数组")
        if rule.effective_from and rule.effective_to and rule.effective_to < rule.effective_from:
            errors.append("规则结束日期不能早于开始日期")
        return errors

    def compile_to_solver(self, rule: RuleDefinition) -> dict[str, Any]:
        return {
            "constraint_instance_id": rule.id,
            "type": rule.rule_type,
            "hardness": rule.hardness,
            "weight": rule.weight_level,
            "scope": rule.scope,
            "parameters": rule.parameters,
        }


class ResourceUnavailableHandler(StructuredRuleHandler):
    rule_type = "resource_unavailable"
    label = "资源不可排"
    category = "时间与资源"
    description = "限制教师、班级或课程在指定星期和节次不能排课。"
    scope_modes = ("all", "grade", "teacher", "class", "requirement")
    form_fields = (
        {"key": "slots", "label": "不可排时段", "field_type": "slot_grid", "required": True},
    )
    required_parameters = ("slots",)
    string_list_parameters = ("slots",)

    def precheck(self, rule: RuleDefinition, context: dict[str, Any]) -> list[RuleIssue]:
        available_slots = set(context.get("slot_keys", []))
        invalid = sorted(set(rule.parameters.get("slots", [])) - available_slots)
        if not invalid:
            return []
        return [
            RuleIssue(
                level="error",
                code="rule.invalid_slot",
                title="不可排规则引用了不存在的节次",
                detail=f"以下节次不属于当前学期作息：{', '.join(invalid)}",
                remediation=("修改规则时间", "检查学期作息"),
            )
        ]


class FixedTimeHandler(StructuredRuleHandler):
    rule_type = "fixed_time"
    label = "固定时间"
    category = "时间与资源"
    description = "把指定课程或活动固定在某个星期和节次。"
    allowed_hardness = ("hard",)
    scope_modes = ("requirement",)
    form_fields = (
        {"key": "slot", "label": "固定时段", "field_type": "slot", "required": True},
        {
            "key": "occurrence",
            "label": "第几次课",
            "field_type": "integer",
            "required": False,
            "minimum": 1,
            "maximum": 20,
        },
    )
    required_parameters = ("slot",)
    string_parameters = ("slot",)


class FixedActivityHandler(StructuredRuleHandler):
    rule_type = "fixed_activity"
    label = "固定活动"
    category = "时间与资源"
    description = "为班级、年级或全校预留一个或多个活动节次，可选择显示在课表中。"
    allowed_hardness = ("hard",)
    scope_modes = ("all", "grade", "class")
    form_fields = (
        {"key": "name", "label": "活动名称", "field_type": "string", "required": True},
        {"key": "slots", "label": "活动时段", "field_type": "slot_grid", "required": True},
        {
            "key": "display_mode",
            "label": "显示方式",
            "field_type": "activity_display_mode",
            "required": True,
        },
    )
    required_parameters = ("name", "slots", "display_mode")
    string_parameters = ("name", "display_mode")
    string_list_parameters = ("slots",)

    def validate_config(self, rule: RuleDefinition) -> list[str]:
        errors = super().validate_config(rule)
        if rule.parameters.get("display_mode") not in {"visible", "reserve_only"}:
            errors.append("display_mode 必须为 visible 或 reserve_only")
        return errors

    def precheck(self, rule: RuleDefinition, context: dict[str, Any]) -> list[RuleIssue]:
        available_slots = set(context.get("slot_keys", []))
        invalid = sorted(set(rule.parameters.get("slots", [])) - available_slots)
        if not invalid:
            return []
        return [
            RuleIssue(
                level="error",
                code="rule.invalid_slot",
                title="固定活动引用了不存在的节次",
                detail=f"以下节次不属于当前学期作息：{', '.join(invalid)}",
                remediation=("修改活动时间", "检查学期作息"),
            )
        ]


class SimultaneousHandler(StructuredRuleHandler):
    rule_type = "simultaneous"
    label = "同时上课"
    category = "课程关系"
    description = "让两项或多项课程任务在相同时间开始。"
    allowed_hardness = ("hard",)
    scope_modes = ("requirement_multi",)
    form_fields = (
        {
            "key": "requirement_ids",
            "label": "同时上课的课程",
            "field_type": "course_requirement_multi",
            "required": True,
        },
    )
    required_parameters = ("requirement_ids",)
    string_list_parameters = ("requirement_ids",)


class NotSimultaneousHandler(StructuredRuleHandler):
    rule_type = "not_simultaneous"
    label = "不得同时上课"
    category = "课程关系"
    description = "禁止选中的课程任务在同一时段重叠。"
    allowed_hardness = ("hard",)
    scope_modes = ("requirement_multi",)
    form_fields = (
        {
            "key": "requirement_ids",
            "label": "不得重叠的课程",
            "field_type": "course_requirement_multi",
            "required": True,
        },
    )
    required_parameters = ("requirement_ids",)
    string_list_parameters = ("requirement_ids",)


class ConsecutiveHandler(StructuredRuleHandler):
    allowed_hardness = ("hard",)
    rule_type = "consecutive"
    schema_version = 2
    label = "连堂规则"
    category = "课程关系"
    description = "分别设置每周连堂次数、每次连续节数和单节次数。"
    scope_modes = ("requirement",)
    form_fields = (
        {
            "key": "block_length",
            "label": "每次连堂节数",
            "field_type": "integer",
            "required": True,
            "minimum": 2,
            "maximum": 6,
        },
        {
            "key": "block_occurrences_per_week",
            "label": "每周连堂次数",
            "field_type": "integer",
            "required": True,
            "minimum": 1,
            "maximum": 20,
        },
        {
            "key": "single_occurrences_per_week",
            "label": "每周单节次数",
            "field_type": "integer",
            "required": True,
            "minimum": 0,
            "maximum": 20,
        },
    )
    required_parameters = (
        "block_length",
        "block_occurrences_per_week",
        "single_occurrences_per_week",
    )
    positive_integer_parameters = ("block_length", "block_occurrences_per_week")

    def validate_config(self, rule: RuleDefinition) -> list[str]:
        if "duration" in rule.parameters and "block_length" not in rule.parameters:
            return super().validate_config(
                RuleDefinition(
                    id=rule.id,
                    rule_type=rule.rule_type,
                    schema_version=rule.schema_version,
                    scope=rule.scope,
                    hardness=rule.hardness,
                    weight_level=rule.weight_level,
                    parameters={
                        "block_length": rule.parameters["duration"],
                        "block_occurrences_per_week": 1,
                        "single_occurrences_per_week": 0,
                    },
                    enabled=rule.enabled,
                    effective_from=rule.effective_from,
                    effective_to=rule.effective_to,
                )
            )
        errors = super().validate_config(rule)
        singles = rule.parameters.get("single_occurrences_per_week")
        if not isinstance(singles, int) or isinstance(singles, bool) or singles < 0:
            errors.append("single_occurrences_per_week 必须为非负整数")
        length = rule.parameters.get("block_length")
        if isinstance(length, int) and not 2 <= length <= 6:
            errors.append("block_length 必须在2到6之间")
        return errors


class DailyMaximumHandler(StructuredRuleHandler):
    rule_type = "daily_maximum"
    label = "每日最多节数"
    category = "课程分布"
    description = "限制同一课程任务每天占用的总节数。"
    scope_modes = ("requirement",)
    form_fields = (
        {
            "key": "maximum",
            "label": "每天最多节数",
            "field_type": "integer",
            "required": True,
            "minimum": 1,
            "maximum": 8,
        },
    )
    required_parameters = ("maximum",)
    positive_integer_parameters = ("maximum",)


class MinimumDistributionHandler(StructuredRuleHandler):
    rule_type = "minimum_distribution"
    label = "最少分布天数"
    category = "课程分布"
    description = "让一周课程尽量分散到足够多的教学日。"
    default_hardness = "soft"
    scope_modes = ("requirement",)
    form_fields = (
        {
            "key": "days",
            "label": "最少教学日",
            "field_type": "integer",
            "required": True,
            "minimum": 1,
            "maximum": 7,
        },
    )
    required_parameters = ("days",)
    positive_integer_parameters = ("days",)


class PrecedenceHandler(StructuredRuleHandler):
    rule_type = "precedence"
    label = "课程先后顺序"
    category = "课程关系"
    description = "要求一项课程在另一项课程首次出现之前完成。"
    scope_modes = ("requirement_pair",)
    form_fields = (
        {
            "key": "before_requirement_id",
            "label": "先安排",
            "field_type": "course_requirement",
            "required": True,
        },
        {
            "key": "after_requirement_id",
            "label": "后安排",
            "field_type": "course_requirement",
            "required": True,
        },
    )
    required_parameters = ("before_requirement_id", "after_requirement_id")
    string_parameters = ("before_requirement_id", "after_requirement_id")


class TeacherContinuityHandler(StructuredRuleHandler):
    rule_type = "teacher_continuity"
    label = "教师连续授课上限"
    category = "教师体验"
    description = "限制教师一天内连续授课的最长节数。"
    scope_modes = ("all", "grade", "teacher")
    form_fields = (
        {
            "key": "maximum",
            "label": "最多连续节数",
            "field_type": "integer",
            "required": True,
            "minimum": 1,
            "maximum": 8,
        },
    )
    required_parameters = ("maximum",)
    positive_integer_parameters = ("maximum",)


class CompactnessHandler(StructuredRuleHandler):
    rule_type = "teacher_compactness"
    label = "教师课表紧凑"
    category = "教师体验"
    description = "减少教师同一天课程之间过长的空档。"
    default_hardness = "soft"
    allowed_hardness = ("soft",)
    default_weight = 4
    scope_modes = ("all", "grade", "teacher")


class MorningPreferenceHandler(StructuredRuleHandler):
    rule_type = "morning_preference"
    label = "主科尽量上午"
    category = "课表优化"
    description = "优先把作用范围内的课程安排在上午。"
    default_hardness = "soft"
    allowed_hardness = ("soft",)
    default_weight = 4
    scope_modes = ("all", "grade", "class", "requirement")


class SlotPreferenceHandler(StructuredRuleHandler):
    rule_type = "slot_preference"
    label = "尽量安排在指定节次"
    category = "课表优化"
    description = "优先把课程起点安排在指定星期和节次，不能满足时保留软限制未满足项。"
    default_hardness = "soft"
    allowed_hardness = ("soft",)
    default_weight = 4
    scope_modes = ("all", "grade", "class", "requirement")
    form_fields = (
        {"key": "slots", "label": "偏好节次", "field_type": "slot_grid", "required": True},
    )
    required_parameters = ("slots",)
    string_list_parameters = ("slots",)


class PreserveBaseHandler(StructuredRuleHandler):
    rule_type = "preserve_base_schedule"
    label = "尽量少改原课表"
    category = "课表优化"
    description = "以已有课表为基础排课时，尽量保留原有位置。"
    default_hardness = "soft"
    allowed_hardness = ("soft",)
    default_weight = 5
    scope_modes = ("all", "grade", "class", "requirement")


@dataclass(slots=True)
class RuleRegistry:
    _handlers: dict[tuple[str, int], RuleHandler] = field(default_factory=dict)

    def register(self, handler: RuleHandler) -> None:
        key = (handler.rule_type, handler.schema_version)
        if key in self._handlers:
            raise ValueError(f"规则处理器重复注册：{key}")
        self._handlers[key] = handler

    def handler_for(self, rule: RuleDefinition) -> RuleHandler:
        if rule.rule_type == "consecutive" and rule.schema_version == 1:
            handler = self._handlers.get(("consecutive", 2))
            if handler is not None:
                return handler
        try:
            return self._handlers[(rule.rule_type, rule.schema_version)]
        except KeyError as exc:
            raise ValueError(
                f"不支持的规则类型或版本：{rule.rule_type}@{rule.schema_version}"
            ) from exc

    def validate(self, rule: RuleDefinition) -> list[str]:
        return self.handler_for(rule).validate_config(rule)

    def catalog(self) -> list[dict[str, Any]]:
        return [
            handler.catalog_item()
            for _, handler in sorted(
                self._handlers.items(),
                key=lambda item: (
                    item[1].category,
                    item[1].label,
                    item[0][1],
                ),
            )
        ]

    @classmethod
    def default(cls) -> RuleRegistry:
        registry = cls()
        for handler in (
            ResourceUnavailableHandler(),
            FixedTimeHandler(),
            FixedActivityHandler(),
            SimultaneousHandler(),
            NotSimultaneousHandler(),
            ConsecutiveHandler(),
            DailyMaximumHandler(),
            MinimumDistributionHandler(),
            PrecedenceHandler(),
            TeacherContinuityHandler(),
            CompactnessHandler(),
            MorningPreferenceHandler(),
            SlotPreferenceHandler(),
            PreserveBaseHandler(),
        ):
            registry.register(handler)
        return registry
