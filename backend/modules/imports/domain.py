from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from backend.shared.errors import DomainError

FieldKind = Literal["string", "integer", "boolean", "string_list"]


@dataclass(frozen=True, slots=True)
class ImportField:
    name: str
    display_name: str
    kind: FieldKind = "string"
    required: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportSchema:
    import_type: str
    display_name: str
    fields: tuple[ImportField, ...]
    dependency_order: int
    row_identity: tuple[str, ...]
    schema_version: int = 1

    @property
    def required_fields(self) -> frozenset[str]:
        return frozenset(field.name for field in self.fields if field.required)

    @property
    def alias_mapping(self) -> dict[str, str]:
        # Explicit labels take precedence; the system field name is accepted as a
        # fallback so files already using system names (AI datasets) still map.
        mapping = {
            alias: field.name
            for field in self.fields
            for alias in (field.display_name, *field.aliases)
        }
        for field in self.fields:
            mapping.setdefault(field.name, field.name)
        return mapping

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(field.name for field in self.fields)

    def json_schema(self) -> dict[str, Any]:
        type_mapping: dict[FieldKind, dict[str, Any]] = {
            "string": {"type": ["string", "null"]},
            "integer": {"type": ["integer", "null"]},
            "boolean": {"type": ["boolean", "null"]},
            "string_list": {
                "oneOf": [
                    {"type": "array", "items": {"type": "string"}},
                    {"type": "string"},
                    {"type": "null"},
                ]
            },
        }
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                field.name: {
                    **type_mapping[field.kind],
                    "description": field.display_name,
                }
                for field in self.fields
            },
            # Required keys must be present, but may be null when the source is
            # ambiguous. The deterministic validator will reject null values.
            "required": list(self.field_names),
        }


class ImportSchemaRegistry:
    def __init__(self, schemas: tuple[ImportSchema, ...]) -> None:
        self._schemas = {schema.import_type: schema for schema in schemas}

    def get(self, import_type: str) -> ImportSchema:
        schema = self._schemas.get(import_type)
        if schema is None:
            raise DomainError("import.unsupported_type", "不支持的导入类型")
        return schema

    def all(self) -> tuple[ImportSchema, ...]:
        return tuple(sorted(self._schemas.values(), key=lambda item: item.dependency_order))

    def auto_mapping(self, import_type: str, headers: Sequence[str]) -> dict[str, str]:
        aliases = self.get(import_type).alias_mapping
        return {header: aliases[header] for header in headers if header in aliases}

    def conversion_json_schema(self) -> dict[str, Any]:
        dataset_variants = []
        for schema in self.all():
            dataset_variants.append(
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "import_type": {"const": schema.import_type},
                        "schema_version": {"const": schema.schema_version},
                        "rows": {"type": "array", "items": schema.json_schema()},
                        "evidence": {"type": "array", "items": {"type": "object"}},
                        "warnings": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": [
                        "import_type",
                        "schema_version",
                        "rows",
                        "evidence",
                        "warnings",
                    ],
                }
            )
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {"enum": ["ready", "needs_clarification"]},
                "datasets": {"type": "array", "items": {"oneOf": dataset_variants}},
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "question": {"type": "string"},
                            "field": {"type": ["string", "null"]},
                            "required": {"type": "boolean"},
                        },
                        "required": ["question", "field", "required"],
                    },
                },
                "assumptions": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["status", "datasets", "questions", "assumptions"],
        }


def _field(
    name: str,
    label: str,
    *,
    kind: FieldKind = "string",
    required: bool = False,
    aliases: tuple[str, ...] = (),
) -> ImportField:
    return ImportField(name, label, kind, required, aliases)


IMPORT_SCHEMA_REGISTRY = ImportSchemaRegistry(
    (
        ImportSchema(
            "teachers",
            "教师信息",
            (
                _field(
                    "employee_no",
                    "教师工号",
                    required=True,
                    aliases=("工号", "teacher_id", "教师编号"),
                ),
                _field("name", "姓名", required=True, aliases=("教师姓名", "teacher_name")),
                _field(
                    "subject_code",
                    "学科",
                    required=True,
                    aliases=("任教学科", "subject", "科目"),
                ),
                _field(
                    "weekly_capacity",
                    "周课时上限",
                    kind="integer",
                    aliases=("weekly_capacity", "capacity", "周容量"),
                ),
                # The school's stated workload. Not a cap: see weekly_capacity.
                _field(
                    "declared_weekly_periods",
                    "申报周课时",
                    kind="integer",
                    aliases=("周课时", "weekly_periods", "工作量"),
                ),
                _field("grade", "年级", aliases=("任教年级",)),
                _field("gender", "性别"),
                _field("position", "职务", aliases=("职位",)),
                _field("employment_status", "在职状态", aliases=("聘用状态",)),
                _field("professional_title", "职称"),
                _field("years_of_service", "教龄", kind="integer"),
                _field("head_teacher_class", "班主任班级"),
                _field(
                    "teaching_class_refs",
                    "任教班级",
                    kind="string_list",
                    aliases=("teaching_classes", "任课班级"),
                ),
                _field(
                    "unavailable_slots",
                    "不可排时间",
                    kind="string_list",
                    aliases=("禁排时间",),
                ),
                _field(
                    "preferred_slots",
                    "偏好时间",
                    kind="string_list",
                    aliases=("意向时间",),
                ),
                _field("max_daily_periods", "每日课时上限", kind="integer"),
                _field("max_consecutive_periods", "连续课时上限", kind="integer"),
                _field("allow_double_period", "允许连堂", kind="boolean"),
                _field("collective_preparation_group", "备课组"),
                _field("special_notes", "备注", aliases=("说明",)),
            ),
            dependency_order=10,
            row_identity=("employee_no",),
        ),
        ImportSchema(
            "rooms",
            "教室",
            (
                _field("name", "教室名称", required=True, aliases=("名称",)),
                _field("room_type", "类型"),
                _field("capacity", "容量", kind="integer", required=True),
                _field("allows_walking", "允许走班", kind="boolean"),
                _field("unavailable_slots", "不可用时间", kind="string_list"),
            ),
            dependency_order=20,
            row_identity=("name",),
        ),
        ImportSchema(
            "admin_classes",
            "行政班",
            (
                _field("name", "班级名称", required=True),
                _field("grade", "年级", required=True),
                _field("class_type", "班级类型"),
                _field("head_teacher_no", "班主任工号"),
                _field("fixed_room_name", "固定教室"),
                _field("student_count", "学生人数", kind="integer"),
            ),
            dependency_order=30,
            row_identity=("name",),
        ),
        ImportSchema(
            "students",
            "学生与选科",
            (
                _field(
                    "student_no",
                    "学号",
                    required=True,
                    aliases=("student_id", "考生号"),
                ),
                _field("name", "姓名", required=True, aliases=("student_name",)),
                _field(
                    "admin_class_name",
                    "行政班",
                    required=True,
                    aliases=("admin_class", "班级"),
                ),
                _field("grade", "年级"),
                _field("gender", "性别"),
                _field("student_type", "学生类型"),
                _field("first_choice", "首选科目"),
                _field("second_choice_1", "再选科目一"),
                _field("second_choice_2", "再选科目二"),
                _field("subject_combination", "组合列"),
                _field("physics_selected", "物理标志", kind="boolean"),
                _field("history_selected", "历史标志", kind="boolean"),
                _field("chemistry_selected", "化学标志", kind="boolean"),
                _field("biology_selected", "生物标志", kind="boolean"),
                _field("politics_selected", "政治标志", kind="boolean"),
                _field("geography_selected", "地理标志", kind="boolean"),
                _field("art_student", "艺术生标志", kind="boolean"),
                _field("selection", "选科组合", kind="string_list"),
                _field("special_tags", "特殊标签", kind="string_list"),
                _field("special_notes", "备注"),
            ),
            dependency_order=40,
            row_identity=("student_no",),
        ),
        ImportSchema(
            "teaching_classes",
            "教学班",
            (
                _field("name", "教学班名称", required=True),
                _field("grade", "年级", required=True),
                _field("subject_code", "科目", required=True),
                _field("teacher_no", "教师工号"),
                _field("room_name", "教室"),
                _field("max_size", "人数上限", kind="integer"),
                _field("weekly_lessons", "周课时", kind="integer"),
                _field("walking_group_code", "走班组"),
            ),
            dependency_order=50,
            row_identity=("name",),
        ),
        ImportSchema(
            "teaching_class_memberships",
            "教学班成员",
            (
                _field("teaching_class_name", "教学班名称", required=True),
                _field("student_no", "学号", required=True),
            ),
            dependency_order=60,
            row_identity=("teaching_class_name", "student_no"),
        ),
        ImportSchema(
            "course_requirements",
            "课程课时",
            (
                _field("subject_code", "科目", required=True),
                _field("target_type", "目标类型", required=True),
                _field("target_name", "目标名称", required=True),
                _field("teacher_no", "教师工号", required=True),
                _field("room_name", "教室"),
                _field("weekly_lessons", "周课时", kind="integer", required=True),
                _field("duration", "连堂节数", kind="integer"),
                _field("walking_group_code", "走班组"),
            ),
            dependency_order=70,
            row_identity=("subject_code", "target_type", "target_name", "teacher_no"),
        ),
        ImportSchema(
            "teacher_unavailable",
            "教师不可排",
            (
                _field("teacher_no", "教师工号", required=True),
                _field("slots", "不可排时间", kind="string_list", required=True),
            ),
            dependency_order=80,
            row_identity=("teacher_no",),
        ),
        ImportSchema(
            "collective_preparation",
            "集体备课",
            (
                _field("grade", "年级", required=True),
                _field("subject_code", "学科", required=True),
                _field("slots", "时间", kind="string_list", required=True),
            ),
            dependency_order=90,
            row_identity=("grade", "subject_code"),
        ),
        ImportSchema(
            "fixed_activities",
            "固定活动",
            (
                _field("name", "活动名称", required=True),
                _field("slot", "时间", required=True),
                _field("scope", "参与范围", required=True),
            ),
            dependency_order=100,
            row_identity=("name", "slot"),
        ),
    )
)
