"""Deterministic roster extraction shared by standard and AI intake."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import AdminClass, Student
from backend.modules.imports.domain import IMPORT_SCHEMA_REGISTRY
from backend.modules.imports.normalization import (
    is_blank,
    parse_boolean,
    parse_non_negative_int,
    split_list,
    subject_code,
)
from backend.services.tabular import parse_tabular
from backend.shared.errors import DomainError


def _parse_source(content: bytes, filename: str) -> Any:
    """Parse only the declared/default UTF-8 encoding for AI intake.

    The AI upload surface has no encoding selector.  Letting the shared parser
    raise ``import.encoding_required`` keeps a GB18030 file from being guessed
    silently; users can select GB18030 in the standard import surface.
    """
    table = parse_tabular(content, filename)
    if table.overflow_rows or table.short_rows or table.unnamed_columns:
        raise DomainError(
            "ai.invalid_file",
            "表格行列结构不完整",
            status=422,
            detail="请修正多余字段、缺失字段或空表头后重新上传。",
        )
    return table


def _canonical_rows(table: Any, import_type: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    mapping = IMPORT_SCHEMA_REGISTRY.auto_mapping(import_type, table.headers)
    rows = [
        {
            "__row__": source.get("__row__"),
            **{target: source.get(column) for column, target in mapping.items()},
        }
        for source in table.rows
    ]
    return rows, mapping


def _selection_parts(row: dict[str, Any]) -> list[str]:
    parts = [
        str(row.get(name) or "").strip()
        for name in ("first_choice", "second_choice_1", "second_choice_2")
        if not is_blank(row.get(name))
    ]
    if not parts:
        value = str(row.get("selection") or row.get("subject_combination") or "").replace(
            "+", "；"
        )
        parts = split_list(value)
    return parts


def _canonical_selection(row: dict[str, Any]) -> list[str]:
    parts = _selection_parts(row)
    codes: list[str] = []
    for value in parts:
        code, _ = subject_code(value)
        if code is None:
            raise DomainError(
                "ai.subject_unresolved",
                "学生选科无法识别",
                status=422,
                detail=f"第 {row.get('__row__')} 行：{value}",
            )
        if code in codes:
            raise DomainError(
                "ai.student_selection",
                "学生选科中存在重复科目",
                status=422,
                detail=f"第 {row.get('__row__')} 行：{code}",
            )
        codes.append(code)
    flagged: set[str] = set()
    for field, code in (
        ("physics_selected", "PHY"),
        ("history_selected", "HIST"),
        ("chemistry_selected", "CHEM"),
        ("biology_selected", "BIO"),
        ("politics_selected", "POL"),
        ("geography_selected", "GEO"),
    ):
        if is_blank(row.get(field)):
            continue
        flag_value = parse_boolean(row.get(field))
        if flag_value is None:
            raise DomainError(
                "ai.student_selection",
                "学生选科标志不是有效的是否值",
                status=422,
                detail=f"第 {row.get('__row__')} 行：{field}",
            )
        if flag_value:
            flagged.add(code)
    if flagged and flagged != set(codes):
        raise DomainError(
            "ai.student_selection",
            "学生选科列与标志列不一致",
            status=422,
            detail=f"第 {row.get('__row__')} 行",
        )
    combination = str(row.get("subject_combination") or "").strip()
    if combination and codes:
        combination_codes: list[str] = []
        for value in split_list(combination.replace("+", "；")):
            code, _ = subject_code(value)
            if code is None:
                raise DomainError(
                    "ai.student_selection",
                    "学生组合列无法识别",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行：{value}",
                )
            combination_codes.append(code)
        if set(combination_codes) != set(codes):
            raise DomainError(
                "ai.student_selection",
                "学生组合列与选科列不一致",
                status=422,
                detail=f"第 {row.get('__row__')} 行",
            )
    if codes:
        primary = {"PHY", "HIST"} & set(codes)
        secondary = {"CHEM", "BIO", "POL", "GEO"} & set(codes)
        if len(codes) != 3 or len(primary) != 1 or len(secondary) != 2:
            raise DomainError(
                "ai.student_selection",
                "学生选科不符合 3+1+2",
                status=422,
                detail=f"第 {row.get('__row__')} 行：{'、'.join(codes)}",
            )
    return codes


def _student_profile(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "gender": row.get("gender"),
        "grade": row.get("grade"),
        "student_type": row.get("student_type"),
        "art_student": row.get("art_student"),
        "first_choice": row.get("first_choice"),
        "second_choice_1": row.get("second_choice_1"),
        "second_choice_2": row.get("second_choice_2"),
        "subject_combination": row.get("subject_combination"),
        "special_tags": row.get("special_tags"),
        "special_notes": row.get("special_notes"),
        "source_row": row.get("__row__"),
    }


def _student_tags(row: dict[str, Any]) -> list[str]:
    tags = split_list(row.get("special_tags"))
    student_type = str(row.get("student_type") or "").strip()
    if student_type and student_type != "普通生" and student_type not in tags:
        tags.append(student_type)
    if parse_boolean(row.get("art_student")) is True and "艺术生" not in tags:
        tags.append("艺术生")
    return tags


def parse_roster(content: bytes, filename: str) -> dict[str, Any] | None:
    """Parse supported CSV/XLSX roster files or return ``None`` for other docs."""
    if not filename.lower().endswith((".csv", ".xlsx")):
        return None
    table = _parse_source(content, filename)
    student_rows, student_mapping = _canonical_rows(table, "students")
    teacher_rows, teacher_mapping = _canonical_rows(table, "teachers")
    student_headers = set(student_mapping.values())
    teacher_headers = set(teacher_mapping.values())

    if {"student_no", "name", "admin_class_name", "grade"} <= student_headers:
        classes: dict[str, dict[str, Any]] = {}
        students: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in student_rows:
            sid = str(row.get("student_no") or "").strip()
            student_name = str(row.get("name") or "").strip()
            class_name = str(row.get("admin_class_name") or "").strip()
            grade = str(row.get("grade") or "").strip()
            if not sid or sid in seen:
                raise DomainError("ai.student_duplicate", "学生名单存在空学号或重复学号")
            if not student_name or not class_name or not grade:
                raise DomainError(
                    "ai.student_class_grade",
                    "学生名单必须提供行政班和年级",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行",
                )
            seen.add(sid)
            art_value = parse_boolean(row.get("art_student"))
            if not is_blank(row.get("art_student")) and art_value is None:
                raise DomainError(
                    "ai.student_selection",
                    "学生艺术生标志不是有效的是否值",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行",
                )
            selection = _canonical_selection(row)
            existing_class = classes.get(class_name)
            if existing_class is not None and existing_class["grade"] != grade:
                raise DomainError(
                    "ai.student_class_grade",
                    "同一行政班不能混用多个年级",
                    status=422,
                    detail=f"行政班 {class_name}：{existing_class['grade']}、{grade}",
                )
            if class_name not in classes:
                classes[class_name] = {
                    "grade": grade,
                    "class_names": [class_name],
                    "class_type": None,
                    "selections": [],
                }
            classes[class_name]["selections"] = sorted(
                set(classes[class_name]["selections"])
                | {subject_code(code)[1] for code in selection}
            )
            students.append(
                {
                    "student_no": sid,
                    "name": student_name,
                    "class_name": class_name,
                    "grade": grade,
                    "selection": selection,
                    "special_tags": _student_tags(row),
                    "source_profile": _student_profile(row),
                }
            )
        return {
            "class_groups": list(classes.values()),
            "_students": students,
            "_source_encoding": table.encoding,
        }

    if {"employee_no", "name", "subject_code"} <= teacher_headers:
        assignments: list[dict[str, Any]] = []
        source_rows: list[dict[str, Any]] = []
        for row in teacher_rows:
            employee_no = str(row.get("employee_no") or "").strip()
            teacher_name = str(row.get("name") or "").strip()
            code, subject_name = subject_code(row.get("subject_code"))
            if not employee_no or not teacher_name:
                raise DomainError(
                    "ai.teacher_identity",
                    "教师名单必须提供工号和姓名",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行",
                )
            if code is None:
                raise DomainError(
                    "ai.subject_unresolved",
                    "教师任教学科无法识别",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行：{row.get('subject_code')}",
                )
            weekly_capacity = parse_non_negative_int(row.get("weekly_capacity"))
            if not is_blank(row.get("weekly_capacity")) and weekly_capacity is None:
                raise DomainError(
                    "ai.teacher_constraint",
                    "教师周课时上限必须为非负整数",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行",
                )
            for field in (
                "declared_weekly_periods",
                "max_daily_periods",
                "max_consecutive_periods",
            ):
                if not is_blank(row.get(field)) and parse_non_negative_int(row.get(field)) is None:
                    raise DomainError(
                        "ai.teacher_constraint",
                        "教师课时限制必须为非负整数",
                        status=422,
                        detail=f"第 {row.get('__row__')} 行：{field}",
                    )
            allow_double = parse_boolean(row.get("allow_double_period"))
            if not is_blank(row.get("allow_double_period")) and allow_double is None:
                raise DomainError(
                    "ai.teacher_constraint",
                    "教师连堂标志不是有效的是否值",
                    status=422,
                    detail=f"第 {row.get('__row__')} 行",
                )
            class_names = split_list(row.get("teaching_class_refs"))
            assignments.append(
                {
                    "teacher_name": teacher_name,
                    "employee_no": employee_no,
                    "grade": str(row.get("grade") or "").strip() or None,
                    "subject_name": subject_name or code,
                    "class_names": class_names,
                    "weekly_capacity": weekly_capacity,
                    "unavailable_slots": split_list(row.get("unavailable_slots")),
                    "preferred_slots": split_list(row.get("preferred_slots")),
                }
            )
            source_rows.append(
                {
                    "employee_no": employee_no,
                    "teacher_name": teacher_name,
                    "subject_code": code,
                    "subject_name": subject_name or code,
                    "grade": row.get("grade"),
                    "declared_weekly_periods": row.get("declared_weekly_periods"),
                    "weekly_capacity": row.get("weekly_capacity"),
                    "max_daily_periods": row.get("max_daily_periods"),
                    "max_consecutive_periods": row.get("max_consecutive_periods"),
                    "allow_double_period": row.get("allow_double_period"),
                    "unavailable_slots": row.get("unavailable_slots"),
                    "preferred_slots": row.get("preferred_slots"),
                    "collective_preparation_group": row.get("collective_preparation_group"),
                    "special_notes": row.get("special_notes"),
                    "gender": row.get("gender"),
                    "position": row.get("position"),
                    "employment_status": row.get("employment_status"),
                    "professional_title": row.get("professional_title"),
                    "years_of_service": row.get("years_of_service"),
                    "head_teacher_class": row.get("head_teacher_class"),
                    "teaching_class_refs": row.get("teaching_class_refs"),
                    "source_row": row.get("__row__"),
                }
            )
        unresolved = []
        if any(item.get("weekly_capacity") in (None, "") for item in assignments):
            unresolved.append(
                {
                    "field": "teacher_limits",
                    "reason": "教师表未提供周课时上限；请确认负载上限与禁排时间。",
                    "raw_text": filename,
                }
            )
        return {
            "teacher_assignments": assignments,
            "_teacher_source": source_rows,
            "unresolved": unresolved,
            "_source_encoding": table.encoding,
        }
    return None


def commit_students(db: Session, school_id: str, term_id: str, rows: list[dict[str, Any]]) -> None:
    classes = {
        c.name: c
        for c in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == school_id, AdminClass.term_id == term_id
            )
        )
    }
    counts: defaultdict[str, int] = defaultdict(int)
    for row in rows:
        classroom = classes.get(row["class_name"])
        if classroom is None or classroom.grade != row["grade"]:
            raise DomainError("ai.student_class", "学生班级引用不明确")
        counts[classroom.name] += 1
        student = db.scalar(
            select(Student).where(
                Student.school_id == school_id, Student.student_no == row["student_no"]
            )
        )
        profile = dict(row.get("source_profile") or {})
        if student is None:
            student = Student(
                school_id=school_id,
                student_no=row["student_no"],
                name=row["name"],
                admin_class_id=classroom.id,
                selection=list(row["selection"]),
                special_tags=list(row.get("special_tags") or []),
                source_profile={"source": "ai_intake", **profile},
            )
            db.add(student)
        else:
            student.name = row["name"]
            student.admin_class_id = classroom.id
            student.selection = list(row["selection"])
            student.special_tags = list(row.get("special_tags") or [])
            student.source_profile = {
                **(student.source_profile or {}),
                "source": "ai_intake",
                **profile,
            }
    for name, count in counts.items():
        if not classes[name].student_count:
            classes[name].student_count = count
    db.flush()
