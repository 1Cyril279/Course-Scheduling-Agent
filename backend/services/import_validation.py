"""Row and reference validation for import batches.

Three issue levels are produced:

- ``error``   blocks the commit entirely.
- ``warning`` is informational and never blocks.
- ``pending`` is visible preview work and blocks the final commit until the
  operator has supplied or explicitly resolved the missing fact.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    ImportBatch,
    ImportIssue,
    Subject,
    Teacher,
    TeachingClass,
)
from backend.modules.imports.domain import ImportSchema
from backend.modules.imports.normalization import (
    is_blank,
    parse_boolean,
    parse_non_negative_int,
    resolve_slots,
    split_list,
    subject_code,
)
from backend.services.schedule_config import assigned_periods, published_config

SECONDARY_FLAGS = (
    ("chemistry_selected", "CHEM"),
    ("biology_selected", "BIO"),
    ("politics_selected", "POL"),
    ("geography_selected", "GEO"),
)
PRIMARY_FLAGS = (("physics_selected", "PHY"), ("history_selected", "HIST"))
ALL_FLAGS = PRIMARY_FLAGS + SECONDARY_FLAGS

_COMBINATION_SPLIT = re.compile(r"[+、,，;；|]")


def issue(
    batch: ImportBatch,
    *,
    row_number: int,
    field: str | None,
    level: str,
    code: str,
    message: str,
) -> ImportIssue:
    return ImportIssue(
        school_id=batch.school_id,
        batch_id=batch.id,
        row_number=row_number,
        field=field,
        level=level,
        code=code,
        message=message,
    )


def term_slots(db: Session, batch: ImportBatch) -> list[dict[str, Any]]:
    config = published_config(db, batch.school_id, batch.term_id)
    if config is None:
        return []
    slots, _ = assigned_periods(db, config)
    return slots


def check_row_values(
    schema: ImportSchema,
    batch: ImportBatch,
    rows: Sequence[dict[str, Any]],
) -> list[ImportIssue]:
    """Generic type checks shared by every import type."""
    issues: list[ImportIssue] = []
    required = set(schema.required_fields)
    mapped = set(batch.mapping.values())
    for row in rows:
        row_number = int(row["__row__"])
        for name in sorted(required):
            # An unmapped column is already reported once at the mapping level;
            # repeating it per row would bury the real row errors.
            if name in mapped and is_blank(row.get(name)):
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field=name,
                        level="error",
                        code="value.required",
                        message=f"第 {row_number} 行缺少必填字段：{name}",
                    )
                )
        for spec in schema.fields:
            value = row.get(spec.name)
            if is_blank(value):
                continue
            if spec.kind == "integer" and parse_non_negative_int(value) is None:
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field=spec.name,
                        level="error",
                        code="value.invalid_number",
                        message=f"第 {row_number} 行的 {spec.display_name} 必须为非负整数",
                    )
                )
            elif spec.kind == "boolean" and parse_boolean(value) is None:
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field=spec.name,
                        level="error",
                        code="value.invalid_boolean",
                        message=f"第 {row_number} 行的 {spec.display_name} 必须为是/否或 1/0",
                    )
                )
    return issues


def check_duplicate_identity(
    schema: ImportSchema,
    batch: ImportBatch,
    rows: Sequence[dict[str, Any]],
) -> list[ImportIssue]:
    issues: list[ImportIssue] = []
    seen: dict[tuple[str, ...], int] = {}
    for row in rows:
        row_number = int(row["__row__"])
        key = tuple(str(row.get(name) or "").strip() for name in schema.row_identity)
        if not any(key):
            continue
        first = seen.get(key)
        if first is None:
            seen[key] = row_number
            continue
        label = "、".join(schema.row_identity)
        issues.append(
            issue(
                batch,
                row_number=row_number,
                field=schema.row_identity[0],
                level="error",
                code="value.duplicate",
                message=f"第 {row_number} 行的 {label} 与第 {first} 行重复：{'、'.join(key)}",
            )
        )
    return issues


def selection_from_row(row: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Derive the selection from the choice columns, falling back to the组合列."""
    parts = [
        str(row.get(name)).strip()
        for name in ("first_choice", "second_choice_1", "second_choice_2")
        if not is_blank(row.get(name))
    ]
    if not parts:
        if not is_blank(row.get("selection")):
            parts = [part for part in _COMBINATION_SPLIT.split(str(row["selection"])) if part]
        elif not is_blank(row.get("subject_combination")):
            parts = [
                part.strip()
                for part in _COMBINATION_SPLIT.split(str(row["subject_combination"]))
                if part.strip()
            ]
    codes: list[str] = []
    unknown: list[str] = []
    for part in parts:
        code, name = subject_code(part)
        if code is None:
            unknown.append(part)
            codes.append(name)
        else:
            codes.append(code)
    return codes, unknown


def _flag_selection(row: dict[str, Any]) -> list[str] | None:
    """Return the selection implied by the boolean flags, or None if absent."""
    present = {
        name: parse_boolean(row.get(name))
        for name, _ in ALL_FLAGS
        if not is_blank(row.get(name))
    }
    if not present:
        return None
    return [code for name, code in ALL_FLAGS if present.get(name) is True]


def validate_students(
    db: Session,
    batch: ImportBatch,
    rows: Sequence[dict[str, Any]],
) -> tuple[list[ImportIssue], dict[str, Any]]:
    issues: list[ImportIssue] = []
    classes = {
        item.name: item
        for item in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == batch.school_id,
                AdminClass.term_id == batch.term_id,
            )
        )
    }
    class_names = {
        str(row.get("admin_class_name")).strip()
        for row in rows
        if not is_blank(row.get("admin_class_name"))
    }
    class_rows: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        class_name = str(row.get("admin_class_name") or "").strip()
        if not class_name:
            continue
        class_rows.setdefault(class_name, []).append(
            (int(row["__row__"]), str(row.get("grade") or "").strip())
        )
    for class_name, entries in class_rows.items():
        existing = classes.get(class_name)
        grades = {grade for _, grade in entries if grade}
        if existing is None:
            for row_number, grade in entries:
                if not grade:
                    issues.append(
                        issue(
                            batch,
                            row_number=row_number,
                            field="grade",
                            level="error",
                            code="class.grade_required",
                            message=f"第 {row_number} 行创建新行政班「{class_name}」时必须提供年级",
                        )
                    )
        if len(grades) > 1:
            for row_number, _ in entries:
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field="grade",
                        level="error",
                        code="class.grade_conflict",
                        message=f"行政班「{class_name}」在同一文件中出现多个年级：{'、'.join(sorted(grades))}",
                    )
                )
        elif existing is not None and grades and existing.grade not in grades:
            for row_number, grade in entries:
                if grade and grade != existing.grade:
                    issues.append(
                        issue(
                            batch,
                            row_number=row_number,
                            field="grade",
                            level="error",
                            code="class.grade_conflict",
                            message=(
                                f"第 {row_number} 行行政班「{class_name}」的年级 {grade}"
                                f"与当前班级年级 {existing.grade} 不一致"
                            ),
                        )
                    )
    for row in rows:
        row_number = int(row["__row__"])
        codes, unknown = selection_from_row(row)
        for name in unknown:
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="first_choice",
                    level="error",
                    code="subject.unresolved",
                    message=f"第 {row_number} 行的选科「{name}」无法识别",
                )
            )
        known = [code for code in codes if code in {c for _, c in ALL_FLAGS}]
        if len(known) != len(set(known)):
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="selection",
                    level="error",
                    code="selection.duplicate",
                    message=f"第 {row_number} 行的选科存在重复科目",
                )
            )
        expected = {code for _, code in ALL_FLAGS}
        if len(known) != 3 or not set(known) <= expected:
            if codes:
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field="selection",
                        level="error",
                        code="selection.rule",
                        message=(
                            f"第 {row_number} 行的选科不符合 3+1+2："
                            "需 1 门首选（物理/历史）加 2 门再选"
                        ),
                    )
                )
        primary = [code for _, code in PRIMARY_FLAGS if code in known]
        secondary = [code for _, code in SECONDARY_FLAGS if code in known]
        if known and (len(primary) != 1 or len(secondary) != 2):
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="selection",
                    level="error",
                    code="selection.rule",
                    message=(
                        f"第 {row_number} 行的选科不符合 3+1+2："
                        f"首选 {len(primary)} 门、再选 {len(secondary)} 门"
                    ),
                )
            )
        flagged = _flag_selection(row)
        if flagged is not None and set(flagged) != set(known):
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="selection",
                    level="error",
                    code="selection.conflict",
                    message=(
                        f"第 {row_number} 行的选科列与标志列不一致："
                        f"选科列为 {known or '空'}，标志列为 {sorted(flagged)}"
                    ),
                )
            )
        combination = row.get("subject_combination")
        if not is_blank(combination) and known:
            combo_codes, _ = selection_from_row(
                {"selection": str(combination).replace("+", ",")}
            )
            if set(combo_codes) != set(known):
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field="subject_combination",
                        level="error",
                        code="selection.conflict",
                        message=(
                            f"第 {row_number} 行的组合列与选科列不一致："
                            f"组合列为 {combo_codes}，选科列为 {known}"
                        ),
                    )
                )
        art = parse_boolean(row.get("art_student"))
        student_type = str(row.get("student_type") or "").strip()
        if art is not None and student_type:
            is_art = "艺术" in student_type
            if art is not is_art:
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field="art_student",
                        level="warning",
                        code="selection.art_conflict",
                        message=(
                            f"第 {row_number} 行的艺术生标志（{art}）"
                            f"与学生类型（{student_type}）不一致"
                        ),
                    )
                )
    new_classes = sorted(class_names - set(classes))
    related = {
        "admin_classes": {
            "existing": len(class_names & set(classes)),
            "create": len(new_classes),
            "create_names": new_classes,
        }
    }
    return issues, related


def validate_teachers(
    db: Session,
    batch: ImportBatch,
    rows: Sequence[dict[str, Any]],
) -> tuple[list[ImportIssue], dict[str, Any]]:
    issues: list[ImportIssue] = []
    slots = term_slots(db, batch)
    configured_subject_rows = list(
        db.scalars(select(Subject).where(Subject.school_id == batch.school_id))
    )
    configured_subjects = {item.code for item in configured_subject_rows}
    configured_subject_by_code = {item.code: item for item in configured_subject_rows}
    existing_teacher_rows = list(
        db.scalars(select(Teacher).where(Teacher.school_id == batch.school_id))
    )
    existing_teachers = {item.employee_no for item in existing_teacher_rows}
    existing_teacher_by_no = {item.employee_no: item for item in existing_teacher_rows}
    admin_class_names = {
        item.name
        for item in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == batch.school_id,
                AdminClass.term_id == batch.term_id,
            )
        )
    }
    teaching_class_rows = list(
        db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == batch.school_id,
                TeachingClass.term_id == batch.term_id,
            )
        )
    )
    teaching_class_names = {item.name for item in teaching_class_rows}
    teaching_class_by_name = {item.name: item for item in teaching_class_rows}
    used_codes: set[str] = set()
    unknown_subjects: set[str] = set()
    unresolved_slots: set[str] = set()
    unresolved_classes: set[str] = set()
    capacity_missing = 0
    for row in rows:
        row_number = int(row["__row__"])
        raw_subject = str(row.get("subject_code") or "").strip()
        code, _ = subject_code(raw_subject)
        if code is None:
            unknown_subjects.add(raw_subject)
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="subject_code",
                    level="error",
                    code="subject.unresolved",
                    message=f"第 {row_number} 行的学科「{raw_subject}」无法识别",
                )
            )
        else:
            used_codes.add(code)
        for column in ("unavailable_slots", "preferred_slots"):
            values = split_list(row.get(column))
            if not values:
                continue
            resolution = resolve_slots(values, slots)
            for value, reason in resolution.unresolved.items():
                unresolved_slots.add(value)
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field=column,
                        level="error",
                        code=reason,
                        message=(
                            f"第 {row_number} 行的 {column} 时段「{value}」"
                            "无法对应到当前作息"
                        ),
                    )
                )
        for column, label in (
            ("head_teacher_class", "班主任班级"),
            ("teaching_class_refs", "任教班级"),
        ):
            names = split_list(row.get(column))
            if not names:
                continue
            unknown = [
                name
                for name in names
                if name not in admin_class_names and name not in teaching_class_names
            ]
            if unknown:
                unresolved_classes.update(unknown)
                issues.append(
                    issue(
                        batch,
                        row_number=row_number,
                        field=column,
                        level="pending",
                        code="pending.class_reference",
                        message=(
                            f"第 {row_number} 行的{label}引用了尚未建立的对象："
                            f"{'、'.join(unknown)}"
                        ),
                    )
                )
            if column != "teaching_class_refs":
                continue
            for name in names:
                teaching_class = teaching_class_by_name.get(name)
                expected_subject = configured_subject_by_code.get(code or "")
                if teaching_class is None or expected_subject is None:
                    continue
                if teaching_class.subject_id != expected_subject.id:
                    issues.append(
                        issue(
                            batch,
                            row_number=row_number,
                            field=column,
                            level="pending",
                            code="pending.class_subject_conflict",
                            message=(
                                f"第 {row_number} 行的教学班「{name}」与教师学科不一致，"
                                "请在预览中确认关系"
                            ),
                        )
                    )
                teacher = existing_teacher_by_no.get(
                    str(row.get("employee_no") or "").strip()
                )
                if teaching_class.teacher_id and (
                    teacher is None or teaching_class.teacher_id != teacher.id
                ):
                    issues.append(
                        issue(
                            batch,
                            row_number=row_number,
                            field=column,
                            level="pending",
                            code="pending.class_teacher_conflict",
                            message=(
                                f"第 {row_number} 行的教学班「{name}」已有其他任课教师，"
                                "系统不会静默覆盖"
                            ),
                        )
                    )
        if is_blank(row.get("weekly_capacity")):
            capacity_missing += 1
        daily = parse_non_negative_int(row.get("max_daily_periods"))
        consecutive = parse_non_negative_int(row.get("max_consecutive_periods"))
        if daily is not None and consecutive is not None and consecutive > daily:
            issues.append(
                issue(
                    batch,
                    row_number=row_number,
                    field="max_consecutive_periods",
                    level="warning",
                    code="value.limit_conflict",
                    message=(
                        f"第 {row_number} 行的连续课时上限（{consecutive}）"
                        f"高于每日课时上限（{daily}）"
                    ),
                )
            )
    if capacity_missing:
        issues.append(
            issue(
                batch,
                row_number=1,
                field="weekly_capacity",
                level="pending",
                code="pending.teacher_capacity",
                message=(
                    f"{capacity_missing} 名教师未提供周课时上限，"
                    "在补齐前不能启动自动排课"
                ),
            )
        )
    unconfigured = sorted(used_codes - configured_subjects)
    if unconfigured:
        issues.append(
            issue(
                batch,
                row_number=1,
                field="subject_code",
                level="pending",
                code="pending.subject_unconfigured",
                message=(
                    "以下科目尚未在本学期配置，需在预览中确认后创建："
                    + "、".join(unconfigured)
                ),
            )
        )
    related = {
        "teachers": {
            "existing": len(
                {
                    str(row.get("employee_no")).strip()
                    for row in rows
                    if str(row.get("employee_no")).strip() in existing_teachers
                }
            ),
            "create": len(
                {
                    str(row.get("employee_no")).strip()
                    for row in rows
                    if str(row.get("employee_no")).strip() not in existing_teachers
                }
            ),
        },
        "subjects": {
            "matched": sorted(used_codes & configured_subjects),
            "unconfigured": unconfigured,
        },
        "unresolved": {
            "subjects": sorted(unknown_subjects),
            "slots": sorted(unresolved_slots),
            "classes": sorted(unresolved_classes),
        },
        "teacher_capacity_missing": capacity_missing,
    }
    return issues, related


TYPE_VALIDATORS = {
    "students": validate_students,
    "teachers": validate_teachers,
}
