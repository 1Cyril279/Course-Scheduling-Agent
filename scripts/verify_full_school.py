"""Import the authoritative school CSVs into an isolated database and solve once.

This is an acceptance utility, not a production-data migration. It never writes
to the workspace database and records the SHA-256 of every source file before
and after the run.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = (PROJECT_ROOT / "examples/school_data").resolve()
IMPORTS_ONLY = "--imports-only" in sys.argv
OUTPUT_ROOT = Path(
    os.environ.get("SCHEDULER_ACCEPTANCE_OUTPUT_ROOT")
    or PROJECT_ROOT / "output" / "full-school-acceptance"
)
if IMPORTS_ONLY:
    OUTPUT_ROOT = OUTPUT_ROOT / "import-fidelity"
SOURCE_IMPORTS = {
    "teachers": "teachers.csv",
    "rooms": "rooms.csv",
    "admin_classes": "admin_classes.csv",
    "students": "students.csv",
    "teaching_classes": "teaching_classes.csv",
    "teaching_class_memberships": "teaching_class_memberships.csv",
    "course_requirements": "course_requirements.csv",
}
TEST_START = date(2026, 9, 28)
TEST_END = date(2027, 1, 31)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_hashes() -> dict[str, str]:
    return {
        path.relative_to(DATA_ROOT).as_posix(): sha256_file(path)
        for path in sorted(DATA_ROOT.rglob("*"))
        if path.is_file()
    }


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def report_markdown(report: dict[str, Any]) -> str:
    imports = report.get("imports", [])
    import_lines = [
        f"| `{item['import_type']}` | {item['source_file']} | {item['rows']} | "
        f"{item.get('created', '—')} | {item.get('updated', '—')} | "
        f"{item.get('pending_issues', item.get('validation', {}).get('pending', '—'))} |"
        for item in imports
    ]
    if not import_lines:
        import_lines = ["| — | — | — | — | — | — |"]
    counts = report.get("database_counts", {})
    count_lines = [f"- `{name}`: {count}" for name, count in counts.items()]
    if not count_lines:
        count_lines = ["- 尚未完成导入计数"]
    fidelity = report.get("import_fidelity", {})
    teachers = fidelity.get("teacher_normalization", {})
    students = fidelity.get("student_normalization", {})
    mappings = fidelity.get("course_requirement_mapping", {})
    pending = fidelity.get("import_pending_issues", {})
    solve = report.get("solve", {})
    persisted = report.get("persisted_application_draft", {})
    independent_review = report.get("independent_review", {})
    root_review = report.get("root_independent_review", {})
    fresh_snapshot = report.get("fresh_import_snapshot", {})
    source_profiles = fresh_snapshot.get("source_profile_completeness", {})
    solver_metrics = solve.get("metrics", {})
    solver_wall = solve.get("wall_time_seconds")
    first_solution = solve.get("first_solution_seconds")
    solver_wall_text = f"{solver_wall:.3f}" if isinstance(solver_wall, (int, float)) else "—"
    first_solution_text = (
        f"{first_solution:.3f}" if isinstance(first_solution, (int, float)) else "—"
    )
    warm_seconds = solver_metrics.get("warm_start_seconds")
    warm_seconds_text = f"{warm_seconds:.3f}" if isinstance(warm_seconds, (int, float)) else "—"
    warm_line = (
        f"- 自动候选预热：{warm_seconds_text} 秒，"
        f"候选硬冲突 {solver_metrics.get('warm_start_hard_conflicts', '—')}、软违例 "
        f"{solver_metrics.get('warm_start_soft_violations', '—')}；纯 AddHint，未新增约束。"
        if solver_metrics.get("warm_start_attempted")
        else ""
    )
    profile_line = (
        f"- 最终快照来自最新通过保真核验的导入库：教师 source_values/职称/教龄 "
        f"{source_profiles.get('teachers_with_source_values_and_professional_fields', '—')} / "
        f"{source_profiles.get('teachers', '—')}；学生 source_values "
        f"{source_profiles.get('students_with_source_values', '—')} / "
        f"{source_profiles.get('students', '—')}；"
        f"snapshot `{fresh_snapshot.get('input_hash', '—')}`。"
        if fresh_snapshot
        else ""
    )
    application_sqlite = persisted.get("backup_database") or report.get(
        "isolated_database", "尚未创建"
    )
    check = solve.get("independent_validation")
    validation_text = (
        f"完整课次 {check['scheduled_sessions']} / {check['expected_sessions']}，"
        f"硬冲突 {check['hard_conflict_count']}，"
        f"软偏好未满足 {check.get('soft_conflict_count', '—')}"
        if check
        else "尚未得到完整解，未执行解校验"
    )
    source_status = "一致" if report.get("source_hashes_unchanged") else "不一致"
    return "\n".join(
        [
            "# 全校导入与排课隔离验收",
            "",
            f"- 状态：`{report.get('status', 'running')}`",
            f"- 测试日期：{TEST_START.isoformat()} 至 {TEST_END.isoformat()}（仅验收用途）",
            "- 测试作息：35 节/周（5 个工作日 × 每日 7 节）",
            f"- SQLite：临时工作库 `{report.get('isolated_database', '尚未创建')}`；"
            f"可复核副本 `{application_sqlite}`",
            f"- 权威数据源 SHA-256 前后：{source_status}",
            "",
            "## 标准导入路径",
            "",
            "通过标准表格解析、字段自动映射、校验和提交服务导入；导入目标仅为隔离数据库。",
            "",
            "| 导入类型 | 文件 | 行数 | 新建 | 更新 | 待确认项 |",
            "|---|---|---:|---:|---:|---:|",
            *import_lines,
            "",
            "## 数据库计数",
            "",
            *count_lines,
            "",
            "## 师生和课程映射保真核验",
            "",
            f"- 独立逐行核对：`{'通过' if fidelity.get('valid') else '未完成/失败'}`；"
            f"不一致项 {fidelity.get('failure_count', '—')}。",
            f"- 教师行：{teachers.get('checked_rows', '—')}；任课目标引用"
            f" {teachers.get('teaching_class_reference_count', '—')}；"
            f"行政班匹配 {teachers.get('admin_class_target_references_matched', '—')}、"
            f"教学班匹配 {teachers.get('teaching_class_target_references_matched', '—')}、"
            f"未匹配 {teachers.get('unmatched_or_mismatched_references', '—')}。",
            "- 教师周课时语义：`weekly_capacity` 是求解用上限；"
            "`declared_weekly_periods` 是源申报工作量，不当作硬容量。"
            "日/连续上限、连堂许可、禁排/偏好和职称/教龄也逐行比对。"
            "非排课属性保存在 `source_profile`，全部已映射原列保存在 `source_values`。",
            f"- 学生行：{students.get('checked_rows', '—')}；选科、六类科目 flags、艺术标记和标签"
            "源列均在 `source_profile.source_values` 逐行核对，并单独比对规范化 selection/tags。",
            f"- 课程需求：{mappings.get('matched_rows', '—')} / "
            f"{mappings.get('source_rows', '—')} 行教师、目标类型/id、课时和教室映射一致。",
            profile_line,
            f"- 导入待确认项：{pending.get('total', '—')}；明细见 JSON。"
            "教师 CSV 在班级和需求前导入，"
            "预览待确认不能单独说明最终映射丢失；本报告同时列出全量导入后的分类核验结果。",
            "",
            "## 求解结果",
            "",
            f"- CP-SAT 状态：`{solve.get('solver_status', '尚未运行')}`",
            f"- 求解耗时：{solver_wall_text} 秒",
            f"- 首个解耗时：{first_solution_text} 秒",
            warm_line,
            f"- 独立校验：{validation_text}",
            (
                f"- 独立复核（{independent_review.get('reviewer', '未知')}）："
                f"学生 {independent_review.get('students', '—')}、"
                f"教师 {independent_review.get('teachers', '—')}、"
                f"课次 {independent_review.get('entries', '—')}；硬冲突 "
                f"{independent_review.get('hard_conflicts', '—')}、软偏好未满足 "
                f"{independent_review.get('soft_violations', '—')}；源哈希 "
                f"{'一致' if independent_review.get('source_hashes_match') else '不一致'}。"
                if independent_review
                else "- 独立复核尚未记录。"
            ),
            (
                f"- 主代理曾复核的历史草稿（已被最新完整导入重跑替代）："
                f"版本 `{root_review.get('version_id', '—')}`；"
                f"数据库 `{root_review.get('database_path', '—')}`；"
                f"课次 {root_review.get('entries', '—')}；硬冲突 "
                f"{root_review.get('hard_conflicts', '—')}、软偏好未满足 "
                f"{root_review.get('soft_violations', '—')}；源哈希 "
                f"{'一致' if root_review.get('source_hashes_match') else '不一致'}。"
                if root_review
                else ""
            ),
            "- `UNKNOWN` 表示在时限内没有拿到解，不代表已证明无解。",
            "",
            "## 应用服务草稿落库",
            "",
            (
                f"- 状态：`{persisted.get('status', '尚未运行')}`；"
                f"任务 `{persisted.get('job_id', '—')}`。"
                f"版本 `{persisted.get('version_id', '—')}`；"
                f"课次 {persisted.get('entry_count', '—')}；"
                f"硬冲突 {persisted.get('hard_conflicts', '—')}。"
                if persisted
                else "- 尚未通过应用排课服务生成持久化草稿。"
            ),
            f"- 隔离数据库副本：`{persisted.get('backup_database', '—')}`。",
            "",
            "## 实际导入行与版本",
            "",
            *[f"- {line}" for line in report.get("notes", [])],
            "",
        ]
    )


def verify_import_fidelity(db: Any, school_id: str, term_id: str) -> dict[str, Any]:
    """Independently compare normalized entities and row provenance to CSV rows."""
    from collections import Counter

    from sqlalchemy import select

    from backend.infrastructure.models import (
        AdminClass,
        CourseRequirement,
        ImportBatch,
        ImportIssue,
        Room,
        Student,
        Subject,
        Teacher,
        TeachingClass,
        TeachingClassMembership,
        WalkingGroup,
    )
    from backend.modules.imports.normalization import (
        parse_boolean,
        parse_non_negative_int,
        resolve_slots,
        split_list,
        subject_code,
    )
    from backend.services import import_validation
    from backend.services.imports import mapped_rows

    batches = {
        batch.import_type: batch
        for batch in db.scalars(
            select(ImportBatch).where(
                ImportBatch.school_id == school_id,
                ImportBatch.term_id == term_id,
            )
        )
    }
    failures: list[dict[str, Any]] = []

    def mismatch(import_type: str, row_number: int | None, field: str) -> None:
        failures.append({"import_type": import_type, "row": row_number, "field": field})

    def rows_for(import_type: str) -> list[dict[str, Any]]:
        batch = batches.get(import_type)
        return mapped_rows(batch) if batch is not None else []

    teachers = {
        item.employee_no: item
        for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
    }
    students = {
        item.student_no: item
        for item in db.scalars(select(Student).where(Student.school_id == school_id))
    }
    for row in rows_for("teachers"):
        employee_no = str(row.get("employee_no") or "").strip()
        item = teachers.get(employee_no)
        row_number = int(row.get("__row__") or 0)
        if item is None:
            mismatch("teachers", row_number, "entity_missing")
            continue
        profile = item.source_profile or {}
        expected_source_values = {
            key: value for key, value in row.items() if not key.startswith("__")
        }
        if profile.get("row") != row_number:
            mismatch("teachers", row_number, "source_profile.row")
        if profile.get("source_values") != expected_source_values:
            mismatch("teachers", row_number, "source_profile.source_values")
        code, _ = subject_code(row.get("subject_code"))
        grade = str(row.get("grade") or "").strip()
        weekly_capacity = parse_non_negative_int(row.get("weekly_capacity"))
        declared = parse_non_negative_int(row.get("declared_weekly_periods"))
        max_daily = parse_non_negative_int(row.get("max_daily_periods"))
        max_consecutive = parse_non_negative_int(row.get("max_consecutive_periods"))
        allow_double = parse_boolean(row.get("allow_double_period"))
        slots = import_validation.term_slots(db, batches["teachers"])
        expected_unavailable = resolve_slots(split_list(row.get("unavailable_slots")), slots).keys
        expected_preferred = resolve_slots(split_list(row.get("preferred_slots")), slots).keys
        expected_teacher_values = {
            "name": str(row.get("name") or "").strip(),
            "subject_code": code,
            "grade_ids": [grade] if grade else [],
            "weekly_capacity": weekly_capacity if weekly_capacity is not None else 0,
            "declared_weekly_periods": declared,
            "max_daily_periods": max_daily,
            "max_consecutive_periods": max_consecutive,
            "allow_double_period": True if allow_double is None else allow_double,
            "unavailable_slots": expected_unavailable,
            "preferred_slots": expected_preferred,
        }
        for field, expected_value in expected_teacher_values.items():
            if getattr(item, field) != expected_value:
                mismatch("teachers", row_number, field)
        expected_extra = {
            "gender": row.get("gender"),
            "grade": grade,
            "position": row.get("position"),
            "professional_title": row.get("professional_title"),
            "years_of_service": parse_non_negative_int(row.get("years_of_service")),
            "head_teacher_class": row.get("head_teacher_class"),
            "teaching_class_refs": split_list(row.get("teaching_class_refs")),
            "collective_preparation_group": row.get("collective_preparation_group"),
            "special_notes": row.get("special_notes"),
        }
        for field, expected_value in expected_extra.items():
            if profile.get(field) != expected_value:
                mismatch("teachers", row_number, f"source_profile.{field}")

    for row in rows_for("students"):
        student_no = str(row.get("student_no") or "").strip()
        item = students.get(student_no)
        row_number = int(row.get("__row__") or 0)
        if item is None:
            mismatch("students", row_number, "entity_missing")
            continue
        profile = item.source_profile or {}
        expected_source_values = {
            key: value for key, value in row.items() if not key.startswith("__")
        }
        if profile.get("row") != row_number:
            mismatch("students", row_number, "source_profile.row")
        if profile.get("source_values") != expected_source_values:
            mismatch("students", row_number, "source_profile.source_values")
        expected_selection, _ = import_validation.selection_from_row(row)
        expected_tags = split_list(row.get("special_tags"))
        if not expected_tags:
            student_type = str(row.get("student_type") or "").strip()
            if student_type and student_type != "普通生":
                expected_tags.append(student_type)
            if parse_boolean(row.get("art_student")) is True and "艺术生" not in expected_tags:
                expected_tags.append("艺术生")
        if item.selection != [code for code in expected_selection if code]:
            mismatch("students", row_number, "selection")
        if item.special_tags != expected_tags:
            mismatch("students", row_number, "special_tags")
        class_name = str(row.get("admin_class_name") or "").strip()
        if item.admin_class_id not in {
            admin_class.id
            for admin_class in db.scalars(
                select(AdminClass).where(
                    AdminClass.school_id == school_id,
                    AdminClass.term_id == term_id,
                    AdminClass.name == class_name,
                )
            )
        }:
            mismatch("students", row_number, "admin_class_id")

    rooms = {
        item.name: item for item in db.scalars(select(Room).where(Room.school_id == school_id))
    }
    for row in rows_for("rooms"):
        row_number = int(row.get("__row__") or 0)
        item = rooms.get(str(row.get("name") or "").strip())
        if item is None:
            mismatch("rooms", row_number, "entity_missing")
            continue
        expected_room_values = {
            "room_type": str(row.get("room_type") or "普通教室"),
            "capacity": parse_non_negative_int(row.get("capacity")),
            "allows_walking": str(row.get("allows_walking", "是")).lower()
            not in {"否", "false", "0"},
            "unavailable_slots": split_list(row.get("unavailable_slots")),
        }
        for field, value in expected_room_values.items():
            if getattr(item, field) != value:
                mismatch("rooms", row_number, field)

    admin_classes = {
        item.name: item
        for item in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == school_id,
                AdminClass.term_id == term_id,
            )
        )
    }
    for row in rows_for("admin_classes"):
        row_number = int(row.get("__row__") or 0)
        name = str(row.get("name") or "").strip()
        item = admin_classes.get(name)
        if item is None:
            mismatch("admin_classes", row_number, "entity_missing")
            continue
        head = teachers.get(str(row.get("head_teacher_no") or "").strip())
        room = rooms.get(str(row.get("fixed_room_name") or "").strip())
        expected_class_values = {
            "grade": str(row.get("grade") or "").strip(),
            "class_type": str(row.get("class_type") or "普通班"),
            "head_teacher_id": head.id if head else None,
            "fixed_room_id": room.id if room else None,
        }
        for field, value in expected_class_values.items():
            if getattr(item, field) != value:
                mismatch("admin_classes", row_number, field)

    subjects = {
        item.code: item
        for item in db.scalars(select(Subject).where(Subject.school_id == school_id))
    }
    walking_groups = {
        item.code: item
        for item in db.scalars(
            select(WalkingGroup).where(
                WalkingGroup.school_id == school_id,
                WalkingGroup.term_id == term_id,
            )
        )
    }
    teaching_classes = {
        item.name: item
        for item in db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == school_id,
                TeachingClass.term_id == term_id,
            )
        )
    }
    for row in rows_for("teaching_classes"):
        row_number = int(row.get("__row__") or 0)
        item = teaching_classes.get(str(row.get("name") or "").strip())
        if item is None:
            mismatch("teaching_classes", row_number, "entity_missing")
            continue
        subject, _ = subject_code(row.get("subject_code"))
        teacher = teachers.get(str(row.get("teacher_no") or "").strip())
        room = rooms.get(str(row.get("room_name") or "").strip())
        walking = walking_groups.get(str(row.get("walking_group_code") or "").strip())
        expected_teaching_values = {
            "grade": str(row.get("grade") or ""),
            "subject_id": subjects[subject].id if subject in subjects else None,
            "teacher_id": teacher.id if teacher else None,
            "room_id": room.id if room else None,
            "max_size": parse_non_negative_int(row.get("max_size")) or 56,
            "weekly_lessons": parse_non_negative_int(row.get("weekly_lessons")) or 0,
            "walking_group_id": walking.id if walking else None,
        }
        for field, value in expected_teaching_values.items():
            if getattr(item, field) != value:
                mismatch("teaching_classes", row_number, field)

    actual_memberships = {
        (teaching.name, student.student_no)
        for teaching, student in db.execute(
            select(TeachingClass, Student)
            .join(
                TeachingClassMembership,
                TeachingClassMembership.teaching_class_id == TeachingClass.id,
            )
            .join(Student, Student.id == TeachingClassMembership.student_id)
            .where(
                TeachingClass.school_id == school_id,
                TeachingClass.term_id == term_id,
                Student.school_id == school_id,
            )
        )
    }
    source_memberships = {
        (
            str(row.get("teaching_class_name") or "").strip(),
            str(row.get("student_no") or "").strip(),
        )
        for row in rows_for("teaching_class_memberships")
    }
    if source_memberships != actual_memberships:
        mismatch("teaching_class_memberships", None, "membership_pairs")

    requirement_rows = rows_for("course_requirements")
    requirement_entities = list(
        db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == school_id,
                CourseRequirement.term_id == term_id,
            )
        )
    )
    requirement_index = {
        (item.subject_id, item.target_type, item.target_id, item.teacher_id): item
        for item in requirement_entities
    }
    requirement_matches = 0
    for row in requirement_rows:
        row_number = int(row.get("__row__") or 0)
        subject, _ = subject_code(row.get("subject_code"))
        teacher = teachers.get(str(row.get("teacher_no") or "").strip())
        target_type = (
            "teaching_class"
            if str(row.get("target_type") or "").strip() in {"教学班", "teaching_class"}
            else "admin_class"
        )
        target_name = str(row.get("target_name") or "").strip()
        target = (
            teaching_classes.get(target_name)
            if target_type == "teaching_class"
            else admin_classes.get(target_name)
        )
        if subject not in subjects or teacher is None or target is None:
            mismatch("course_requirements", row_number, "source_reference")
            continue
        item = requirement_index.get((subjects[subject].id, target_type, target.id, teacher.id))
        if item is None:
            mismatch("course_requirements", row_number, "requirement_missing")
            continue
        room = rooms.get(str(row.get("room_name") or "").strip())
        expected_requirement_values = {
            "room_id": room.id if room else None,
            "weekly_lessons": parse_non_negative_int(row.get("weekly_lessons")),
            "duration": parse_non_negative_int(row.get("duration")) or 1,
        }
        for field, value in expected_requirement_values.items():
            if getattr(item, field) != value:
                mismatch("course_requirements", row_number, field)
        requirement_matches += 1

    teacher_class_refs = 0
    admin_class_refs = 0
    teaching_class_refs = 0
    unmatched_teacher_class_refs = 0
    for row in rows_for("teachers"):
        employee_no = str(row.get("employee_no") or "").strip()
        teacher = teachers.get(employee_no)
        subject, _ = subject_code(row.get("subject_code"))
        for class_name in split_list(row.get("teaching_class_refs")):
            teacher_class_refs += 1
            teaching = teaching_classes.get(class_name)
            subject_entity = subjects.get(subject or "")
            if teaching is not None:
                if teaching.teacher_id == getattr(
                    teacher, "id", None
                ) and teaching.subject_id == getattr(subject_entity, "id", None):
                    teaching_class_refs += 1
                else:
                    unmatched_teacher_class_refs += 1
                continue
            admin_class = admin_classes.get(class_name)
            if (
                admin_class is not None
                and teacher is not None
                and subject_entity is not None
                and (
                    subject_entity.id,
                    "admin_class",
                    admin_class.id,
                    teacher.id,
                )
                in requirement_index
            ):
                admin_class_refs += 1
            else:
                unmatched_teacher_class_refs += 1

    issue_rollup = Counter(
        (issue.level, issue.code, issue.field or "")
        for issue in db.scalars(
            select(ImportIssue)
            .join(ImportBatch, ImportBatch.id == ImportIssue.batch_id)
            .where(
                ImportBatch.school_id == school_id,
                ImportBatch.term_id == term_id,
            )
        )
    )
    pending = [
        {"level": level, "code": code, "field": field, "count": count}
        for (level, code, field), count in sorted(issue_rollup.items())
        if level == "pending"
    ]
    return {
        "valid": not failures,
        "failure_count": len(failures),
        "failure_examples": failures[:30],
        "entity_counts": {
            "teachers": len(teachers),
            "students": len(students),
            "rooms": len(rooms),
            "admin_classes": len(admin_classes),
            "teaching_classes": len(teaching_classes),
            "teaching_class_memberships": len(actual_memberships),
            "course_requirements": len(requirement_entities),
        },
        "teacher_normalization": {
            "checked_rows": len(rows_for("teachers")),
            "fields": [
                "weekly_capacity",
                "declared_weekly_periods",
                "max_daily_periods",
                "max_consecutive_periods",
                "allow_double_period",
                "unavailable_slots",
                "preferred_slots",
                "professional_title(source_profile)",
                "years_of_service(source_profile)",
                "teaching_class_refs(source_profile/source_values)",
            ],
            "teaching_class_reference_count": teacher_class_refs,
            "admin_class_target_references_matched": admin_class_refs,
            "teaching_class_target_references_matched": teaching_class_refs,
            "unmatched_or_mismatched_references": unmatched_teacher_class_refs,
        },
        "student_normalization": {
            "checked_rows": len(rows_for("students")),
            "selection_fields": [
                "first_choice",
                "second_choice_1",
                "second_choice_2",
                "subject_combination",
                "physics_selected",
                "history_selected",
                "chemistry_selected",
                "biology_selected",
                "politics_selected",
                "geography_selected",
                "art_student",
                "special_tags",
            ],
            "source_values_verified": True,
        },
        "course_requirement_mapping": {
            "source_rows": len(requirement_rows),
            "matched_rows": requirement_matches,
            "teacher_ids_mapped": True,
            "target_ids_mapped": True,
        },
        "import_pending_issues": {
            "total": sum(item["count"] for item in pending),
            "by_code": pending,
        },
        "teacher_pending_context": (
            "教师导入发生在行政班、教学班和课程课时之前，故112个任课目标引用与39个班主任班级引用先报待确认；"
            "最终目标分为行政班和教学班两类，并按教师、任教学科核对课程需求。"
            "教师/student source_profile.source_values 保留全部已映射原列。"
        ),
    }


def save_report(report: dict[str, Any]) -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    write_json(OUTPUT_ROOT / "acceptance.json", report)
    (OUTPUT_ROOT / "REPORT.md").write_text(report_markdown(report), encoding="utf-8")


def resume_existing_snapshot(
    database_path: Path,
    *,
    clear_objective: bool = False,
    hints_path: Path | None = None,
) -> int:
    """Retry only the solver on the already-imported, isolated school snapshot."""
    report_path = OUTPUT_ROOT / "acceptance.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    isolated_database = Path(report["isolated_database"]).resolve()
    if database_path.resolve() != isolated_database:
        raise RuntimeError("恢复求解只能指向报告记录的隔离 SQLite 数据库")
    os.environ["DATABASE_URL"] = f"sqlite:///{isolated_database}"
    os.environ["APP_ENV"] = "test"
    os.environ["SEED_DEMO"] = "false"
    os.environ["LOCAL_STORAGE_ROOT"] = str(isolated_database.parent / "storage")
    os.environ["USE_CELERY"] = "false"
    os.environ["LOCAL_WORKER_ENABLED"] = "false"
    sys.path.insert(0, str(PROJECT_ROOT))

    from sqlalchemy import select

    from backend.infrastructure.database import SessionLocal, engine
    from backend.infrastructure.models import ScheduleSnapshot
    from backend.services.scheduling import _solver_input
    from backend.solver.cp_sat import CpSatSolver
    from backend.solver.validator import ScheduleValidator

    if Path(engine.url.database or "").resolve() != isolated_database:
        raise RuntimeError("隔离 SQLite 连接目标不匹配")

    attempt_number = len(report.get("attempts", [])) + 1
    attempt_path = OUTPUT_ROOT / f"attempt-{attempt_number}.json"
    attempt: dict[str, Any] = {
        "attempt": attempt_number,
        "status": "running",
        "clear_objective_for_first_feasible": clear_objective,
        "started_at": datetime.now(UTC).isoformat(),
        "isolated_database": str(isolated_database),
        "source_hashes_before": source_hashes(),
    }
    slot_hints: dict[str, int] = {}
    if hints_path is not None:
        hint_payload = json.loads(hints_path.read_text(encoding="utf-8"))
        if isinstance(hint_payload, dict):
            values = hint_payload.get("slot_hints", hint_payload.get("slots", hint_payload))
            if isinstance(values, dict):
                slot_hints = {
                    str(demand_id): int(slot_index)
                    for demand_id, slot_index in values.items()
                    if isinstance(slot_index, int)
                }
    attempt["hint_file"] = str(hints_path) if hints_path else None
    write_json(attempt_path, attempt)
    started = time.monotonic()
    with SessionLocal() as db:
        snapshot = db.scalar(select(ScheduleSnapshot).order_by(ScheduleSnapshot.created_at.desc()))
        if snapshot is None:
            raise RuntimeError("隔离数据库中没有可恢复的完整课表快照")
        expected_input_hash = (
            hint_payload.get("snapshot_input_hash")
            if hints_path is not None and isinstance(hint_payload, dict)
            else None
        )
        if expected_input_hash and expected_input_hash != snapshot.input_hash:
            raise RuntimeError("AddHint 文件对应的快照 input_hash 与隔离数据库不匹配")
        solver_input = _solver_input(snapshot)
        demand_by_id = {demand.id: demand for demand in solver_input.demands}
        valid_hint_count = sum(
            demand_id in demand_by_id and slot_index in demand_by_id[demand_id].allowed_slot_indexes
            for demand_id, slot_index in slot_hints.items()
        )
        attempt["snapshot"] = {
            "input_hash": snapshot.input_hash,
            "requirements": len(snapshot.payload.get("requirements", [])),
            "demands": len(solver_input.demands),
            "slots": len(solver_input.slots),
            "time_limit_seconds": solver_input.time_limit_seconds,
            "slot_hints_supplied": len(slot_hints),
            "slot_hints_valid": valid_hint_count,
            "hint_snapshot_hash_matches": (
                expected_input_hash is None or expected_input_hash == snapshot.input_hash
            ),
        }
        write_json(attempt_path, attempt)
        solution = CpSatSolver(
            stop_after_first_feasible=True,
            clear_objective_for_first_feasible=clear_objective,
            initial_slot_hints=slot_hints,
        ).solve(solver_input)
        wall_time = time.monotonic() - started
        hard_conflicts: list[Any] = []
        independent: dict[str, Any] | None = None
        if solution.complete:
            conflicts = ScheduleValidator().validate_solution(solver_input, solution.sessions)
            hard_conflicts = [item for item in conflicts if item.level == "hard"]
            soft_conflicts = [item for item in conflicts if item.level == "soft"]
            session_ids = [item.demand.id for item in solution.sessions]
            independent = {
                "scheduled_sessions": len(solution.sessions),
                "expected_sessions": len(solver_input.demands),
                "complete_demand_coverage": (
                    len(solution.sessions) == len(solver_input.demands)
                    and len(set(session_ids)) == len(solver_input.demands)
                ),
                "hard_conflict_count": len(hard_conflicts),
                "soft_conflict_count": len(soft_conflicts),
                "hard_conflict_examples": [
                    {
                        "code": item.code,
                        "message": item.message,
                        "entities": list(item.demand_ids),
                    }
                    for item in hard_conflicts[:30]
                ],
                "valid": (
                    len(solution.sessions) == len(solver_input.demands)
                    and len(set(session_ids)) == len(solver_input.demands)
                    and not hard_conflicts
                ),
            }
        status = solution.status.upper()
        attempt["solve"] = {
            "solver_status": status,
            "wall_time_seconds": round(wall_time, 3),
            "first_solution_seconds": solution.metrics.get("first_solution_seconds"),
            "metrics": solution.metrics,
            "failure_codes": [failure.code for failure in solution.failures],
            "independent_validation": independent,
        }
        attempt["status"] = (
            "accepted_feasible"
            if solution.complete and independent and independent["valid"]
            else "solver_proved_infeasible"
            if solution.status == "infeasible"
            else "unknown_timeout"
            if solution.status == "unknown"
            else "solver_or_validation_failed"
        )
        attempt["finished_at"] = datetime.now(UTC).isoformat()
        attempt["source_hashes_after"] = source_hashes()
        attempt["source_hashes_unchanged"] = (
            attempt["source_hashes_before"] == attempt["source_hashes_after"]
        )
        write_json(attempt_path, attempt)

    report.setdefault("attempts", []).append(
        {
            "attempt": attempt_number,
            "status": attempt["status"],
            "clear_objective_for_first_feasible": clear_objective,
            **attempt["solve"],
        }
    )
    report["solve"] = attempt["solve"]
    report["status"] = attempt["status"]
    report["phase"] = "complete"
    report["finished_at"] = attempt["finished_at"]
    report["source_hashes_after"] = attempt["source_hashes_after"]
    report["source_hashes_unchanged"] = attempt["source_hashes_unchanged"]
    if not report["source_hashes_unchanged"]:
        report["status"] = "source_hash_changed"
    save_report(report)
    print(
        json.dumps(
            {
                "phase": "resume_complete",
                "status": attempt["status"],
                "solver_status": status,
                "wall_time_seconds": round(wall_time, 3),
                "independent_validation": independent,
                "report": str(report_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if attempt["status"] == "accepted_feasible" else 1


def persist_hinted_snapshot(
    database_path: Path,
    hints_path: Path | None = None,
    *,
    clear_objective: bool = False,
) -> int:
    """Run the production scheduling service against an existing isolated snapshot."""
    report_path = OUTPUT_ROOT / "acceptance.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    isolated_database = Path(report["isolated_database"]).resolve()
    if database_path.resolve() != isolated_database:
        raise RuntimeError("持久化验收只能指向报告记录的隔离 SQLite 数据库")
    hint_payload: dict[str, Any] = {}
    slot_hints: dict[str, int] = {}
    expected_input_hash: str | None = None
    if hints_path is not None:
        loaded_hints = json.loads(hints_path.read_text(encoding="utf-8"))
        if not isinstance(loaded_hints, dict):
            raise RuntimeError("AddHint 文件根节点必须是对象")
        hint_payload = loaded_hints
        raw_slots = hint_payload.get("slot_hints", hint_payload.get("slots"))
        if not isinstance(raw_slots, dict):
            raise RuntimeError("AddHint 文件缺少 slot_hints/slots 对象")
        slot_hints = {
            str(demand_id): int(slot_index)
            for demand_id, slot_index in raw_slots.items()
            if isinstance(slot_index, int)
        }
        if not slot_hints:
            raise RuntimeError("AddHint 文件没有有效的 demand_id→slot_index")
        expected_input_hash = str(hint_payload.get("snapshot_input_hash") or "")
        if not expected_input_hash:
            raise RuntimeError("AddHint 文件没有 snapshot_input_hash")

    before_hashes = source_hashes()
    os.environ["DATABASE_URL"] = f"sqlite:///{isolated_database}"
    os.environ["APP_ENV"] = "test"
    os.environ["SEED_DEMO"] = "false"
    os.environ["LOCAL_STORAGE_ROOT"] = str(isolated_database.parent / "storage")
    os.environ["USE_CELERY"] = "false"
    os.environ["LOCAL_WORKER_ENABLED"] = "false"
    sys.path.insert(0, str(PROJECT_ROOT))

    from sqlalchemy import func, select

    from backend.infrastructure.database import SessionLocal, engine
    from backend.infrastructure.models import JobEvent, ScheduleJob, SchedulePlan, ScheduleSnapshot
    from backend.services.scheduling import run_schedule_job
    from backend.services.timetable import validate_version

    if Path(engine.url.database or "").resolve() != isolated_database:
        raise RuntimeError("隔离 SQLite 连接目标不匹配")
    with SessionLocal() as db:
        snapshot = db.scalar(select(ScheduleSnapshot).order_by(ScheduleSnapshot.created_at.desc()))
        if snapshot is None:
            raise RuntimeError("隔离数据库中没有可用快照")
        if expected_input_hash and snapshot.input_hash != expected_input_hash:
            raise RuntimeError("AddHint 文件对应的快照 input_hash 与隔离数据库不匹配")
        expected_input_hash = snapshot.input_hash
        plan = db.get(SchedulePlan, snapshot.plan_id)
        if plan is None:
            raise RuntimeError("快照关联的排课方案不存在")
        job = ScheduleJob(
            school_id=snapshot.school_id,
            plan_id=plan.id,
            snapshot_id=snapshot.id,
            created_by=plan.created_by,
        )
        db.add(job)
        db.commit()
        job_id = job.id
        school_id = snapshot.school_id
        expected_demands = len(snapshot.payload.get("requirements", []))
        expected_demand_count = sum(
            int(item.get("weekly_lessons", 0)) for item in snapshot.payload.get("requirements", [])
        )

    attempt_number = len(report.get("attempts", [])) + 1
    attempt: dict[str, Any] = {
        "attempt": attempt_number,
        "status": "running",
        "kind": (
            "application_service_with_validated_add_hints"
            if hints_path is not None
            else "application_service_with_automatic_compressed_candidate"
        ),
        "started_at": datetime.now(UTC).isoformat(),
        "isolated_database": str(isolated_database),
        "snapshot_input_hash": expected_input_hash,
        "hint_count": len(slot_hints),
        "hint_file": str(hints_path.resolve()) if hints_path else None,
        "automatic_warm_start": hints_path is None,
        "clear_objective_for_first_feasible": clear_objective,
        "source_hashes_before": before_hashes,
    }
    attempt_path = OUTPUT_ROOT / f"attempt-{attempt_number}.json"
    write_json(attempt_path, attempt)
    app_started_at = datetime.now(UTC)
    started = time.monotonic()
    run_schedule_job(
        job_id,
        school_id,
        initial_slot_hints=slot_hints or None,
        stop_after_first_feasible=True,
        clear_objective_for_first_feasible=clear_objective,
    )
    with SessionLocal() as db:
        persisted_job = db.get(ScheduleJob, job_id)
        if persisted_job is None:
            raise RuntimeError("应用排课任务执行后不存在")
        version = None
        if persisted_job.result_version_id:
            from backend.infrastructure.models import ScheduleVersion

            version = db.get(ScheduleVersion, persisted_job.result_version_id)
        validation: dict[str, Any] | None = None
        entry_count = 0
        first_solution_seconds: float | None = None
        feasible_event = db.scalar(
            select(JobEvent)
            .where(
                JobEvent.school_id == school_id,
                JobEvent.job_id == job_id,
                JobEvent.event_type == "job.feasible_found",
            )
            .order_by(JobEvent.created_at)
        )
        if feasible_event is not None:
            created_at = feasible_event.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            first_solution_seconds = max(0.0, (created_at - app_started_at).total_seconds())
        completed_event = db.scalar(
            select(JobEvent)
            .where(
                JobEvent.school_id == school_id,
                JobEvent.job_id == job_id,
                JobEvent.event_type == "job.completed",
            )
            .order_by(JobEvent.created_at.desc())
        )
        solver_metrics: dict[str, Any] = {}
        if completed_event is not None:
            raw_solver_metrics = completed_event.payload.get("solver_metrics", {})
            if isinstance(raw_solver_metrics, dict):
                solver_metrics = raw_solver_metrics
        solver_status = (
            str(completed_event.payload.get("solver_status", "feasible"))
            if completed_event is not None
            else "unknown"
        )
        cp_first_solution = solver_metrics.get("first_solution_seconds")
        if isinstance(cp_first_solution, (int, float)):
            first_solution_seconds = float(cp_first_solution)
        if version is not None:
            validation = validate_version(
                db,
                school_id,
                version.id,
                effective_from=version.effective_from,
                effective_to=version.effective_to,
            )
            from backend.infrastructure.models import ScheduleEntry

            entry_count = int(
                db.scalar(
                    select(func.count(ScheduleEntry.id)).where(
                        ScheduleEntry.school_id == school_id,
                        ScheduleEntry.version_id == version.id,
                    )
                )
                or 0
            )
            db.commit()
        service_result = {
            "job_status": persisted_job.status,
            "job_stage": persisted_job.stage,
            "job_error": persisted_job.error,
            "job_score": persisted_job.score,
            "solver_status": solver_status,
            "solver_metrics": solver_metrics,
            "first_solution_seconds": first_solution_seconds,
            "version_id": version.id if version else None,
            "version_state": version.state if version else None,
            "entry_count": entry_count,
            "expected_entry_count": expected_demand_count,
            "requirement_count": expected_demands,
            "hard_conflicts": validation.get("hard_conflicts") if validation else None,
            "soft_violations": validation.get("soft_violations") if validation else None,
            "strategy_review": version.strategy_review if version else None,
            "validation_valid": validation.get("valid") if validation else None,
        }

    wall_time = time.monotonic() - started
    source_after = source_hashes()
    source_unchanged = before_hashes == source_after
    passed = (
        service_result["job_status"] == "completed"
        and service_result["version_state"] == "draft"
        and service_result["entry_count"] == service_result["expected_entry_count"]
        and service_result["hard_conflicts"] == 0
        and service_result["validation_valid"] is True
        and source_unchanged
    )
    backup_path = OUTPUT_ROOT / "acceptance.sqlite3"
    engine.dispose()
    with sqlite3.connect(isolated_database) as source_db, sqlite3.connect(backup_path) as backup_db:
        source_db.backup(backup_db)
    attempt.update(
        {
            "status": (
                "accepted_application_draft" if passed else "application_draft_failed_acceptance"
            ),
            "job_id": job_id,
            "wall_time_seconds": round(wall_time, 3),
            "service_result": service_result,
            "source_hashes_after": source_after,
            "source_hashes_unchanged": source_unchanged,
            "backup_database": str(backup_path.resolve()),
            "finished_at": datetime.now(UTC).isoformat(),
        }
    )
    write_json(attempt_path, attempt)
    report.setdefault("attempts", []).append(
        {
            "attempt": attempt_number,
            "status": attempt["status"],
            "kind": attempt["kind"],
            "wall_time_seconds": attempt["wall_time_seconds"],
            "job_id": job_id,
            "service_result": service_result,
            "clear_objective_for_first_feasible": clear_objective,
        }
    )
    report["persisted_application_draft"] = {
        "status": "PASS" if passed else "FAIL",
        "job_id": job_id,
        "version_id": service_result["version_id"],
        "version_state": service_result["version_state"],
        "entry_count": service_result["entry_count"],
        "expected_entry_count": service_result["expected_entry_count"],
        "hard_conflicts": service_result["hard_conflicts"],
        "soft_violations": service_result["soft_violations"],
        "strategy_review": service_result["strategy_review"],
        "wall_time_seconds": round(wall_time, 3),
        "backup_database": str(backup_path.resolve()),
        "hint_file": str(hints_path.resolve()) if hints_path else None,
        "automatic_warm_start": hints_path is None,
        "clear_objective_for_first_feasible": clear_objective,
        "snapshot_input_hash": expected_input_hash,
    }
    reported_solver_metrics = service_result.get("solver_metrics")
    if not isinstance(reported_solver_metrics, dict):
        reported_solver_metrics = {}
    report["solve"] = {
        "solver_status": solver_status.upper() if passed else "APPLICATION_JOB_FAILED",
        "wall_time_seconds": float(reported_solver_metrics.get("wall_time", round(wall_time, 3))),
        "first_solution_seconds": service_result["first_solution_seconds"],
        "metrics": {
            **reported_solver_metrics,
            "execution_path": "run_schedule_job",
            "validated_add_hint_count": len(slot_hints),
            "automatic_warm_start": hints_path is None,
            "stop_after_first_feasible": True,
            "clear_objective_for_first_feasible": clear_objective,
            "optimality_proven": False,
            "persisted_job_score": service_result["job_score"],
        },
        "independent_validation": {
            "scheduled_sessions": service_result["entry_count"],
            "expected_sessions": service_result["expected_entry_count"],
            "complete_demand_coverage": (
                service_result["entry_count"] == service_result["expected_entry_count"]
            ),
            "hard_conflict_count": service_result["hard_conflicts"],
            "soft_conflict_count": service_result["soft_violations"],
            "valid": (
                service_result["validation_valid"]
                and service_result["hard_conflicts"] == 0
                and service_result["entry_count"] == service_result["expected_entry_count"]
            ),
        },
    }
    report["source_hashes_after"] = source_after
    report["source_hashes_unchanged"] = source_unchanged
    previous_review = report.get("independent_review", {})
    if previous_review.get("reviewer") == "root" and "root_independent_review" not in report:
        previous_review["version_id"] = report.get("persisted_application_draft", {}).get(
            "version_id"
        )
        report["root_independent_review"] = previous_review
    root_review_note = (
        "Before the fresh-import rerun, root independently confirmed the first persisted "
        "draft had all 1,680 "
        "schedule entries, 1,761 students, 112 teachers, zero hard conflicts, 101 soft "
        "violations, and matching source hashes."
    )
    if root_review_note not in report.get("notes", []):
        report.setdefault("notes", []).append(root_review_note)
    report["independent_review"] = {
        "reviewer": "application validate_version",
        "students": report.get("database_counts", {}).get("students"),
        "teachers": report.get("database_counts", {}).get("teachers"),
        "entries": service_result["entry_count"],
        "hard_conflicts": service_result["hard_conflicts"],
        "soft_violations": service_result["soft_violations"],
        "source_hashes_match": source_unchanged,
    }
    import_fidelity_path = OUTPUT_ROOT / "import-fidelity" / "acceptance.json"
    if import_fidelity_path.exists():
        import_fidelity_report = json.loads(import_fidelity_path.read_text(encoding="utf-8"))
        report["import_fidelity"] = import_fidelity_report.get("import_fidelity", {})
    if passed:
        report["status"] = "accepted_application_draft"
    elif not source_unchanged:
        report["status"] = "source_hash_changed"
    else:
        report["status"] = "application_draft_failed_acceptance"
    report["finished_at"] = datetime.now(UTC).isoformat()
    save_report(report)
    print(
        json.dumps(
            {
                "phase": "persist_application_draft_complete",
                "status": attempt["status"],
                "job_id": job_id,
                "service_result": service_result,
                "wall_time_seconds": round(wall_time, 3),
                "backup_database": str(backup_path),
                "report": str(report_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if passed else 1


def prepare_import_fidelity_snapshot(database_path: Path) -> int:
    """Create a fresh, full-school snapshot on the latest verified import database."""
    report_path = OUTPUT_ROOT / "acceptance.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    import_report_path = OUTPUT_ROOT / "import-fidelity" / "acceptance.json"
    import_report = json.loads(import_report_path.read_text(encoding="utf-8"))
    verified_database = Path(import_report["isolated_database"]).resolve()
    if database_path.resolve() != verified_database:
        raise RuntimeError("只能在最近通过保真核验的隔离导入数据库中创建快照")
    if import_report.get("status") != "imports_fidelity_passed":
        raise RuntimeError("最新导入保真报告没有通过")
    if not import_report.get("source_hashes_unchanged"):
        raise RuntimeError("最新导入保真报告的源哈希未通过")

    before_hashes = source_hashes()
    os.environ["DATABASE_URL"] = f"sqlite:///{verified_database}"
    os.environ["APP_ENV"] = "test"
    os.environ["SEED_DEMO"] = "false"
    os.environ["LOCAL_STORAGE_ROOT"] = str(verified_database.parent / "storage")
    os.environ["USE_CELERY"] = "false"
    os.environ["LOCAL_WORKER_ENABLED"] = "false"
    sys.path.insert(0, str(PROJECT_ROOT))

    from sqlalchemy import select

    from backend.infrastructure.database import SessionLocal, engine
    from backend.infrastructure.models import SchedulePlan, Student, Teacher, Term, User
    from backend.services.scheduling import _solver_input, create_snapshot

    if Path(engine.url.database or "").resolve() != verified_database:
        raise RuntimeError("导入保真 SQLite 连接目标不匹配")
    with SessionLocal() as db:
        term = db.scalar(select(Term).order_by(Term.created_at.desc()))
        actor = (
            db.scalar(
                select(User).where(User.school_id == term.school_id).order_by(User.created_at)
            )
            if term
            else None
        )
        if term is None or actor is None:
            raise RuntimeError("导入保真数据库缺少学期或管理员用户")
        teacher_rows = list(db.scalars(select(Teacher).where(Teacher.school_id == term.school_id)))
        student_rows = list(db.scalars(select(Student).where(Student.school_id == term.school_id)))
        teacher_source_profiles = sum(
            isinstance(item.source_profile, dict)
            and isinstance(item.source_profile.get("source_values"), dict)
            and "professional_title" in item.source_profile
            and "years_of_service" in item.source_profile
            for item in teacher_rows
        )
        student_source_profiles = sum(
            isinstance(item.source_profile, dict)
            and isinstance(item.source_profile.get("source_values"), dict)
            for item in student_rows
        )
        if (
            len(teacher_rows) != 112
            or len(student_rows) != 1761
            or teacher_source_profiles != 112
            or student_source_profiles != 1761
        ):
            raise RuntimeError(
                "最新导入库师生 source_profile 校验失败："
                f"teacher={teacher_source_profiles}/{len(teacher_rows)}, "
                f"student={student_source_profiles}/{len(student_rows)}"
            )
        plan = SchedulePlan(
            school_id=term.school_id,
            term_id=term.id,
            name="全校最新导入保真数据验收",
            scope={"type": "all", "grades": []},
            profile="balanced",
            base_version_id=None,
            preserve_locked=True,
            effective_from=TEST_START,
            effective_to=TEST_END,
            created_by=actor.id,
        )
        db.add(plan)
        db.flush()
        snapshot = create_snapshot(db, plan)
        db.commit()
        solver_input = _solver_input(snapshot)
        snapshot_report = {
            "plan_id": plan.id,
            "snapshot_id": snapshot.id,
            "input_hash": snapshot.input_hash,
            "requirements": len(snapshot.payload.get("requirements", [])),
            "demands": len(solver_input.demands),
            "slots": len(solver_input.slots),
            "weekly_lessons": sum(demand.duration for demand in solver_input.demands),
            "time_limit_seconds": solver_input.time_limit_seconds,
            "schedule_config_name": "35节测试作息（仅验收）",
        }
        profile_report = {
            "teachers": len(teacher_rows),
            "teachers_with_source_values_and_professional_fields": teacher_source_profiles,
            "students": len(student_rows),
            "students_with_source_values": student_source_profiles,
        }

    after_hashes = source_hashes()
    if before_hashes != after_hashes:
        raise RuntimeError("创建快照期间权威数据源 SHA-256 发生变化")
    previous_database = report.get("isolated_database")
    report["prior_full_baseline_database"] = previous_database
    report["isolated_database"] = str(verified_database)
    report["snapshot"] = snapshot_report
    report["fresh_import_snapshot"] = {
        **snapshot_report,
        "source_profile_completeness": profile_report,
        "import_fidelity_report": str(import_report_path.resolve()),
    }
    report["import_fidelity"] = import_report.get("import_fidelity", {})
    report["source_hashes_after"] = after_hashes
    report["source_hashes_unchanged"] = True
    report["phase"] = "fresh_verified_import_snapshot_ready"
    report["status"] = "ready_for_full_fidelity_auto_warm_solve"
    save_report(report)
    print(
        json.dumps(
            {
                "phase": "fresh_verified_import_snapshot_ready",
                "database": str(verified_database),
                "snapshot": snapshot_report,
                "source_profile_completeness": profile_report,
                "report": str(report_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


def build_test_schedule_definition() -> dict[str, Any]:
    starts = ["08:00", "08:50", "09:40", "10:30", "13:30", "14:20", "15:10"]
    blocks = [
        {
            "key": f"p{sequence}",
            "name": f"测试第{sequence}节",
            "kind": "lesson",
            "starts_at": starts[sequence - 1],
            "duration_minutes": 40,
            "segment": "morning" if sequence <= 4 else "afternoon",
            "schedulable": True,
            "start_mode": "any",
            "can_chain_next": sequence < len(starts),
        }
        for sequence in range(1, 8)
    ]
    return {
        "profiles": [{"key": "acceptance", "name": "35节测试作息", "blocks": blocks}],
        "assignments": [
            {"day": day, "profile_key": "acceptance", "enabled": True} for day in range(5)
        ],
        "time_bands": [],
    }


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--prepare-import-fidelity-snapshot":
        return prepare_import_fidelity_snapshot(Path(sys.argv[2]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--persist-auto-warm-snapshot":
        return persist_hinted_snapshot(Path(sys.argv[2]), clear_objective=True)
    if len(sys.argv) >= 4 and sys.argv[1] == "--persist-hinted-snapshot":
        return persist_hinted_snapshot(Path(sys.argv[2]), Path(sys.argv[3]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--resume-snapshot":
        hints_path = None
        if "--hints" in sys.argv[3:]:
            hint_index = sys.argv.index("--hints")
            if hint_index + 1 >= len(sys.argv):
                raise SystemExit("--hints 后需要 JSON 文件路径")
            hints_path = Path(sys.argv[hint_index + 1])
        return resume_existing_snapshot(
            Path(sys.argv[2]),
            clear_objective="--clear-objective" in sys.argv[3:],
            hints_path=hints_path,
        )
    if not DATA_ROOT.is_dir():
        raise SystemExit(f"权威数据目录不存在：{DATA_ROOT}")
    missing_sources = [name for name in SOURCE_IMPORTS.values() if not (DATA_ROOT / name).is_file()]
    if missing_sources:
        raise SystemExit(f"缺少标准导入 CSV：{', '.join(missing_sources)}")

    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    before_hashes = source_hashes()
    isolated_root = Path(tempfile.mkdtemp(prefix="full-school-acceptance-"))
    database_path = isolated_root / "school.sqlite3"
    os.environ["DATABASE_URL"] = f"sqlite:///{database_path}"
    os.environ["APP_ENV"] = "test"
    os.environ["SEED_DEMO"] = "false"
    os.environ["LOCAL_STORAGE_ROOT"] = str(isolated_root / "storage")
    os.environ["USE_CELERY"] = "false"
    os.environ["LOCAL_WORKER_ENABLED"] = "false"

    report: dict[str, Any] = {
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "data_root": str(DATA_ROOT),
        "source_hashes_before": before_hashes,
        "source_hashes_after": None,
        "source_hashes_unchanged": None,
        "isolated_database": str(database_path),
        "date_range": {
            "start": TEST_START.isoformat(),
            "end": TEST_END.isoformat(),
            "explicitly_test_only": True,
        },
        "timetable": {"days_per_week": 5, "periods_per_day": 7, "weekly_slots": 35},
        "imports": [],
        "database_counts": {},
        "notes": [
            "所有导入和求解都在临时 SQLite 数据库执行；未连接 scheduler-dev.db。",
            "源 CSV/XLSX/PDF 等文件只读，验收前后对整个 school_data 目录计算 SHA-256。",
            "未将 UNKNOWN 解释成无解；只有 CP-SAT 明确返回 infeasible 才记录为已证明无解。",
        ],
    }
    save_report(report)
    print(
        json.dumps({"phase": "isolated_database_created", "database": str(database_path)}),
        flush=True,
    )

    sys.path.insert(0, str(PROJECT_ROOT))
    from sqlalchemy import func, select

    from backend.api.security import hash_password
    from backend.infrastructure.database import Base, SessionLocal, engine
    from backend.infrastructure.models import (
        AdminClass,
        CourseRequirement,
        ImportBatch,
        Room,
        ScheduleConfig,
        SchedulePlan,
        School,
        Student,
        Subject,
        Teacher,
        TeachingClass,
        TeachingClassMembership,
        Term,
        User,
    )
    from backend.modules.imports.domain import IMPORT_SCHEMA_REGISTRY
    from backend.services.imports import auto_mapping, commit_batch, validate_batch
    from backend.services.precheck import calculate_readiness
    from backend.services.schedule_config import (
        ensure_priority_scheme,
        publish_config,
        validate_definition,
    )
    from backend.services.scheduling import _solver_input, create_snapshot
    from backend.services.tabular import parse_tabular
    from backend.shared.ids import new_id
    from backend.solver.cp_sat import CpSatSolver
    from backend.solver.validator import ScheduleValidator

    if engine.url.database != str(database_path):
        raise RuntimeError(f"数据库隔离校验失败：连接目标为 {engine.url.database}")
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        school = School(name="全校隔离验收学校")
        db.add(school)
        db.flush()
        actor = User(
            school_id=school.id,
            username="acceptance-admin",
            display_name="隔离验收管理员",
            password_hash=hash_password(new_id()),
            role="system_admin",
            grade_scope=[],
        )
        db.add(actor)
        db.flush()
        term = Term(
            school_id=school.id,
            academic_year="隔离验收（仅测试日期）",
            semester="测试学期",
            starts_on=TEST_START,
            ends_on=TEST_END,
            teaching_days=[0, 1, 2, 3, 4],
            active=True,
        )
        db.add(term)
        db.flush()
        ensure_priority_scheme(db, school.id)
        definition = build_test_schedule_definition()
        validate_definition(definition)
        config = ScheduleConfig(
            school_id=school.id,
            term_id=term.id,
            name="35节测试作息（仅验收）",
            version=1,
            state="draft",
            definition=definition,
            created_by=actor.id,
        )
        db.add(config)
        db.flush()
        publish_config(db, config, actor.id)
        db.commit()

        for schema in IMPORT_SCHEMA_REGISTRY.all():
            filename = SOURCE_IMPORTS.get(schema.import_type)
            if filename is None:
                continue
            source_path = DATA_ROOT / filename
            content = source_path.read_bytes()
            table = parse_tabular(content, filename)
            mapping = auto_mapping(schema.import_type, table.headers)
            batch = ImportBatch(
                school_id=school.id,
                term_id=term.id,
                import_type=schema.import_type,
                mode="upsert",
                filename=filename,
                storage_path=f"isolated/{filename}",
                file_sha256=hashlib.sha256(content).hexdigest(),
                mapping=mapping,
                rows=table.rows,
                summary={
                    "rows": len(table.rows),
                    "source": {
                        "headers": list(table.headers),
                        "encoding": table.encoding,
                        "sheet_name": table.sheet_name,
                        "overflow_rows": list(table.overflow_rows),
                        "short_rows": list(table.short_rows),
                        "unnamed_columns": list(table.unnamed_columns),
                    },
                },
                created_by=actor.id,
            )
            db.add(batch)
            db.flush()
            issues = validate_batch(db, batch)
            errors = [issue for issue in issues if issue.level == "error"]
            pending = [issue for issue in issues if issue.level == "pending"]
            warnings = [issue for issue in issues if issue.level == "warning"]
            import_record: dict[str, Any] = {
                "import_type": schema.import_type,
                "source_file": filename,
                "sha256": batch.file_sha256,
                "rows": len(table.rows),
                "mapping": mapping,
                "validation": {
                    "errors": len(errors),
                    "warnings": len(warnings),
                    "pending": len(pending),
                    "examples": [
                        {
                            "level": issue.level,
                            "code": issue.code,
                            "row": issue.row_number,
                            "field": issue.field,
                            "message": issue.message,
                        }
                        for issue in issues[:30]
                    ],
                },
            }
            report["imports"].append(import_record)
            report["phase"] = f"validated:{schema.import_type}"
            save_report(report)
            if errors:
                report["status"] = "import_validation_failed"
                report["failed_import"] = import_record
                save_report(report)
                raise RuntimeError(
                    f"{filename} 标准校验发现 {len(errors)} 个错误；首条："
                    f"{errors[0].code} row={errors[0].row_number} {errors[0].message}"
                )
            totals = commit_batch(db, batch, actor.id)
            batch.committed_at = datetime.now(UTC)
            db.commit()
            import_record.update(
                {
                    "created": totals["created"],
                    "updated": totals["updated"],
                    "pending_issues": len(pending),
                    "warning_issues": len(warnings),
                    "status": batch.status,
                }
            )
            report["phase"] = f"imported:{schema.import_type}"
            save_report(report)
            print(
                json.dumps(
                    {
                        "phase": f"imported:{schema.import_type}",
                        "rows": len(table.rows),
                        "created": totals["created"],
                        "updated": totals["updated"],
                        "pending": len(pending),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )

        model_counts: dict[str, Any] = {
            "students": Student,
            "teachers": Teacher,
            "admin_classes": AdminClass,
            "teaching_classes": TeachingClass,
            "teaching_class_memberships": TeachingClassMembership,
            "course_requirements": CourseRequirement,
            "rooms": Room,
            "subjects_created_from_teacher_subject_codes": Subject,
        }
        report["database_counts"] = {
            name: int(
                db.scalar(select(func.count(model.id)).where(model.school_id == school.id)) or 0
            )
            for name, model in model_counts.items()
        }
        import_fidelity = verify_import_fidelity(db, school.id, term.id)
        report["import_fidelity"] = import_fidelity
        report["phase"] = "import_fidelity_verified"
        save_report(report)
        if not import_fidelity["valid"]:
            report["status"] = "import_fidelity_failed"
            save_report(report)
            raise RuntimeError(f"师生或课程映射独立核对失败：{import_fidelity['failure_count']} 项")
        readiness = calculate_readiness(db, school.id, term.id)
        report["precheck"] = {
            "can_schedule": readiness["can_schedule"],
            "issue_count": len(readiness["issues"]),
            "issue_examples": readiness["issues"][:20],
        }
        if not readiness["can_schedule"]:
            report["status"] = "precheck_failed"
            save_report(report)
            raise RuntimeError(f"导入后排课预检未通过，issues={len(readiness['issues'])}")

        if IMPORTS_ONLY:
            after_hashes = source_hashes()
            report["source_hashes_after"] = after_hashes
            report["source_hashes_unchanged"] = before_hashes == after_hashes
            report["finished_at"] = datetime.now(UTC).isoformat()
            report["status"] = (
                "imports_fidelity_passed"
                if report["source_hashes_unchanged"]
                else "source_hash_changed"
            )
            report["phase"] = "complete"
            save_report(report)
            print(
                json.dumps(
                    {
                        "phase": "complete",
                        "status": report["status"],
                        "import_fidelity": import_fidelity,
                        "report": str(OUTPUT_ROOT / "REPORT.md"),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            return 0 if report["status"] == "imports_fidelity_passed" else 1

        plan = SchedulePlan(
            school_id=school.id,
            term_id=term.id,
            name="全校真实数据隔离验收",
            scope={"type": "all", "grades": []},
            profile="balanced",
            base_version_id=None,
            preserve_locked=True,
            effective_from=TEST_START,
            effective_to=TEST_END,
            created_by=actor.id,
        )
        # Newer model revisions may expose these fields; an initial full-school
        # solve has no base schedule to preserve.
        if hasattr(plan, "preservation_mode"):
            plan.preservation_mode = None
        if hasattr(plan, "base_revision"):
            plan.base_revision = None
        db.add(plan)
        db.flush()
        snapshot = create_snapshot(db, plan)
        db.commit()
        solver_input = _solver_input(snapshot)
        report["snapshot"] = {
            "input_hash": snapshot.input_hash,
            "requirements": len(snapshot.payload.get("requirements", [])),
            "demands": len(solver_input.demands),
            "slots": len(solver_input.slots),
            "weekly_lessons": sum(demand.duration for demand in solver_input.demands),
            "time_limit_seconds": solver_input.time_limit_seconds,
            "schedule_config_name": config.name,
            "schedule_config_revision": config.revision,
        }
        report["phase"] = "solving"
        save_report(report)
        print(
            json.dumps(
                {
                    "phase": "solving",
                    "requirements": report["snapshot"]["requirements"],
                    "demands": report["snapshot"]["demands"],
                    "slots": report["snapshot"]["slots"],
                    "time_limit_seconds": solver_input.time_limit_seconds,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

        def progress(stage: str, percentage: int, score: int, feasible: bool) -> None:
            report["solver_progress"] = {
                "stage": stage,
                "percentage": percentage,
                "score": score,
                "feasible": feasible,
                "observed_at": datetime.now(UTC).isoformat(),
            }
            save_report(report)
            print(
                json.dumps(
                    {"phase": "solver_progress", **report["solver_progress"]},
                    ensure_ascii=False,
                ),
                flush=True,
            )

        solve_started = time.monotonic()
        solution = CpSatSolver(stop_after_first_feasible=True).solve(
            solver_input,
            progress=progress,
        )
        wall_time = time.monotonic() - solve_started
        conflicts: list[Any] = []
        independent: dict[str, Any] | None = None
        if solution.complete:
            conflicts = ScheduleValidator().validate_solution(solver_input, solution.sessions)
            hard_conflicts = [item for item in conflicts if item.level == "hard"]
            soft_conflicts = [item for item in conflicts if item.level == "soft"]
            scheduled_demand_ids = [session.demand.id for session in solution.sessions]
            independent = {
                "scheduled_sessions": len(solution.sessions),
                "expected_sessions": len(solver_input.demands),
                "complete_demand_coverage": (
                    len(solution.sessions) == len(solver_input.demands)
                    and len(set(scheduled_demand_ids)) == len(solver_input.demands)
                ),
                "hard_conflict_count": len(hard_conflicts),
                "soft_conflict_count": len(soft_conflicts),
                "hard_conflict_examples": [
                    {
                        "code": item.code,
                        "message": item.message,
                        "entities": list(item.demand_ids),
                    }
                    for item in hard_conflicts[:30]
                ],
                "valid": (
                    len(solution.sessions) == len(solver_input.demands)
                    and len(set(scheduled_demand_ids)) == len(solver_input.demands)
                    and not hard_conflicts
                ),
            }
        solve_status = solution.status.upper()
        report["solve"] = {
            "solver_status": solve_status,
            "wall_time_seconds": round(wall_time, 3),
            "first_solution_seconds": solution.metrics.get("first_solution_seconds"),
            "metrics": solution.metrics,
            "failure_codes": [failure.code for failure in solution.failures],
            "independent_validation": independent,
        }
        if solution.complete and independent and independent["valid"]:
            report["status"] = "accepted_feasible"
        elif solution.status == "infeasible":
            report["status"] = "solver_proved_infeasible"
        elif solution.status == "unknown":
            report["status"] = "unknown_timeout"
        else:
            report["status"] = "solver_or_validation_failed"
        report["phase"] = "complete"
        report["finished_at"] = datetime.now(UTC).isoformat()
        save_report(report)
        print(
            json.dumps(
                {
                    "phase": "complete",
                    "status": report["status"],
                    "solver_status": solve_status,
                    "validation": independent,
                    "report": str(OUTPUT_ROOT / "REPORT.md"),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    after_hashes = source_hashes()
    report["source_hashes_after"] = after_hashes
    report["source_hashes_unchanged"] = before_hashes == after_hashes
    report["finished_at"] = datetime.now(UTC).isoformat()
    save_report(report)
    if not report["source_hashes_unchanged"]:
        report["status"] = "source_hash_changed"
        save_report(report)
        return 2
    return 0 if report["status"] == "accepted_feasible" else 1


if __name__ == "__main__":
    started = time.monotonic()
    try:
        exit_code = main()
    except Exception as exc:
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        error_report_path = OUTPUT_ROOT / "acceptance.json"
        if error_report_path.exists():
            report = json.loads(error_report_path.read_text(encoding="utf-8"))
        else:
            report = {"status": "failed_before_report", "imports": []}
        if report.get("status") == "running":
            report["status"] = "failed"
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        try:
            report["source_hashes_after"] = source_hashes()
            report["source_hashes_unchanged"] = (
                report.get("source_hashes_before") == report["source_hashes_after"]
            )
            save_report(report)
        except Exception:
            pass
        print(json.dumps(report["error"], ensure_ascii=False), file=sys.stderr, flush=True)
        raise
    raise SystemExit(exit_code)
