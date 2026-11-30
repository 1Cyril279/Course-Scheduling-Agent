from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    ImportBatch,
    ImportIssue,
    Room,
    RuleRecord,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
    WalkingGroup,
)
from backend.modules.imports.domain import IMPORT_SCHEMA_REGISTRY
from backend.modules.imports.normalization import (
    parse_boolean,
    parse_non_negative_int,
    resolve_slots,
    split_list,
    subject_code,
)
from backend.services import import_validation
from backend.shared.errors import DomainError

# Compatibility projections for callers that still import these constants.
# Their source of truth is the domain registry.
IMPORT_FIELDS = {
    schema.import_type: schema.alias_mapping for schema in IMPORT_SCHEMA_REGISTRY.all()
}
REQUIRED_FIELDS = {
    schema.import_type: set(schema.required_fields) for schema in IMPORT_SCHEMA_REGISTRY.all()
}


def auto_mapping(import_type: str, headers: Sequence[str]) -> dict[str, str]:
    return IMPORT_SCHEMA_REGISTRY.auto_mapping(import_type, headers)


def mapped_rows(batch: ImportBatch) -> list[dict[str, Any]]:
    schema = IMPORT_SCHEMA_REGISTRY.get(batch.import_type)
    allowed_targets = set(schema.field_names)
    return [
        {
            "__row__": row.get("__row__"),
            **{
                system_field: row.get(excel_column)
                for excel_column, system_field in batch.mapping.items()
                if system_field in allowed_targets
            },
        }
        for row in batch.rows
    ]


def ensure_batch_grade_scope(
    db: Session,
    batch: ImportBatch,
    allowed_grades: set[str],
) -> None:
    """Reject imports that cannot be proven to stay inside the caller's grades."""
    if not allowed_grades:
        raise DomainError(
            "auth.grade_forbidden",
            "账号没有可管理的年级范围",
            status=403,
        )
    rows = mapped_rows(batch)
    grades: set[str] = set()
    if batch.import_type in {
        "admin_classes",
        "teaching_classes",
        "collective_preparation",
    }:
        grades = {str(row.get("grade") or "").strip() for row in rows if row.get("grade")}
    elif batch.import_type == "students":
        names = {
            str(row.get("admin_class_name") or "").strip()
            for row in rows
            if row.get("admin_class_name")
        }
        existing_classes = {
            item.name: item
            for item in db.scalars(
                select(AdminClass).where(
                    AdminClass.school_id == batch.school_id,
                    AdminClass.term_id == batch.term_id,
                    AdminClass.name.in_(names),
                )
            )
        }
        grades = {str(item.grade).strip() for item in existing_classes.values() if item.grade}
        new_class_grades: dict[str, set[str]] = {}
        for row in rows:
            class_name = str(row.get("admin_class_name") or "").strip()
            if not class_name or class_name in existing_classes:
                continue
            new_class_grades.setdefault(class_name, set()).update(
                {str(row.get("grade") or "").strip()}
                - {""}
            )
        if names and any(not values for name, values in new_class_grades.items()):
            raise DomainError(
                "entity.reference_invalid",
                "新行政班缺少年级，无法校验权限范围",
                status=409,
            )
        for values in new_class_grades.values():
            grades.update(values)
        if len(grades) == 0 and names:
            raise DomainError(
                "entity.reference_invalid",
                "导入引用的行政班不存在或不属于当前学期",
                status=409,
            )
    elif batch.import_type == "teaching_class_memberships":
        class_names = {
            str(row.get("teaching_class_name") or "").strip()
            for row in rows
            if row.get("teaching_class_name")
        }
        grades = set(
            db.scalars(
                select(TeachingClass.grade).where(
                    TeachingClass.school_id == batch.school_id,
                    TeachingClass.term_id == batch.term_id,
                    TeachingClass.name.in_(class_names),
                )
            )
        )
        student_numbers = {
            str(row.get("student_no") or "").strip() for row in rows if row.get("student_no")
        }
        student_grades = set(
            db.scalars(
                select(AdminClass.grade)
                .join(Student, Student.admin_class_id == AdminClass.id)
                .where(
                    Student.school_id == batch.school_id,
                    Student.student_no.in_(student_numbers),
                    AdminClass.school_id == batch.school_id,
                    AdminClass.term_id == batch.term_id,
                )
            )
        )
        grades.update(student_grades)
        if class_names and not grades:
            raise DomainError(
                "entity.reference_invalid",
                "教学班成员导入引用的班级或学生不存在",
                status=409,
            )
    elif batch.import_type == "course_requirements":
        target_names = {
            str(row.get("target_name") or "").strip() for row in rows if row.get("target_name")
        }
        grades = set(
            db.scalars(
                select(AdminClass.grade).where(
                    AdminClass.school_id == batch.school_id,
                    AdminClass.term_id == batch.term_id,
                    AdminClass.name.in_(target_names),
                )
            )
        ) | set(
            db.scalars(
                select(TeachingClass.grade).where(
                    TeachingClass.school_id == batch.school_id,
                    TeachingClass.term_id == batch.term_id,
                    TeachingClass.name.in_(target_names),
                )
            )
        )
    elif batch.import_type == "fixed_activities":
        grades = {str(row.get("scope") or "").strip() for row in rows if row.get("scope")}
    elif batch.import_type == "teacher_unavailable":
        teacher_numbers = {
            str(row.get("teacher_no") or "").strip() for row in rows if row.get("teacher_no")
        }
        teacher_grades = [
            set(item.grade_ids)
            for item in db.scalars(
                select(Teacher).where(
                    Teacher.school_id == batch.school_id,
                    Teacher.employee_no.in_(teacher_numbers),
                )
            )
        ]
        if len(teacher_grades) != len(teacher_numbers) or any(
            not item or not item.issubset(allowed_grades) for item in teacher_grades
        ):
            raise DomainError(
                "auth.grade_forbidden",
                "教师不可排导入包含共享教师或权限范围外教师",
                status=403,
            )
        return
    else:
        raise DomainError(
            "auth.grade_forbidden",
            "该导入类型会修改跨年级共享资源，仅教务管理员可执行",
            status=403,
        )
    if not grades or not grades.issubset(allowed_grades):
        raise DomainError(
            "auth.grade_forbidden",
            "导入数据包含权限范围外年级，或无法确定所属年级",
            status=403,
        )


def _split(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    text = str(value).replace("，", ",").replace("；", ";")
    delimiter = ";" if ";" in text else ","
    return [item.strip() for item in text.split(delimiter) if item.strip()]


def _source_profile(
    batch: ImportBatch,
    row: dict[str, Any],
    extra: dict[str, Any],
) -> dict[str, Any]:
    """Provenance for one imported row, so nothing in the source is lost."""
    return {
        "batch_id": batch.id,
        "filename": batch.filename,
        "sha256": batch.file_sha256,
        "row": row.get("__row__"),
        "import_type": batch.import_type,
        "source_values": {key: value for key, value in row.items() if not key.startswith("__")},
        **extra,
    }


def _student_tags(row: dict[str, Any]) -> list[str]:
    tags = split_list(row.get("special_tags"))
    if tags:
        return tags
    student_type = str(row.get("student_type") or "").strip()
    if student_type and student_type != "普通生":
        tags.append(student_type)
    if parse_boolean(row.get("art_student")) is True and "艺术生" not in tags:
        tags.append("艺术生")
    return tags


def _link_head_teachers(db: Session, school_id: str, term_id: str) -> None:
    """Apply head-teacher declarations onto classes that now exist.

    The two batches can arrive in either order, so whichever runs last performs
    the link. A declaration naming a class that still does not exist stays in
    ``source_profile`` and is reported as pending rather than dropped.
    """
    classes = list(
        db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == school_id,
                AdminClass.term_id == term_id,
            )
        )
    )
    if not classes:
        return
    by_name = {item.name: item for item in classes}
    for teacher in db.scalars(select(Teacher).where(Teacher.school_id == school_id)):
        declared = str((teacher.source_profile or {}).get("head_teacher_class") or "").strip()
        if not declared:
            continue
        target = by_name.get(declared)
        if target is not None and target.head_teacher_id != teacher.id:
            target.head_teacher_id = teacher.id
            target.revision = (target.revision or 0) + 1


def validate_batch(db: Session, batch: ImportBatch) -> list[ImportIssue]:
    db.execute(delete(ImportIssue).where(ImportIssue.batch_id == batch.id))
    schema = IMPORT_SCHEMA_REGISTRY.get(batch.import_type)
    issues: list[ImportIssue] = []
    source = (batch.summary or {}).get("source") or {}
    source_headers = {
        str(name) for name in source.get("headers", [])
    } if isinstance(source, dict) else set()
    mapping_error = False
    if source_headers:
        for column in sorted(set(batch.mapping) - source_headers):
            mapping_error = True
            issues.append(
                import_validation.issue(
                    batch,
                    row_number=1,
                    field=column,
                    level="error",
                    code="mapping.source_unknown",
                    message=f"映射引用了文件中不存在的来源列：{column}",
                )
            )
    for target in sorted(batch.mapping.values()):
        if target not in schema.field_names:
            mapping_error = True
            issues.append(
                import_validation.issue(
                    batch,
                    row_number=1,
                    field=target or None,
                    level="error",
                    code="mapping.target_unknown",
                    message=f"映射引用了未知系统字段：{target or '空'}",
                )
            )
    duplicate_targets = sorted(
        target
        for target in set(batch.mapping.values())
        if list(batch.mapping.values()).count(target) > 1
    )
    for target in duplicate_targets:
        mapping_error = True
        issues.append(
            import_validation.issue(
                batch,
                row_number=1,
                field=target,
                level="error",
                code="mapping.duplicate_target",
                message=f"系统字段被多个来源列重复映射：{target}",
            )
        )
    source_metadata = source if isinstance(source, dict) else {}
    for row_number in source_metadata.get("overflow_rows", []):
        issues.append(
            import_validation.issue(
                batch,
                row_number=int(row_number),
                field=None,
                level="error",
                code="file.row_overflow",
                message=f"第 {row_number} 行包含超过表头数量的字段，不能安全导入",
            )
        )
    for row_number in source_metadata.get("short_rows", []):
        issues.append(
            import_validation.issue(
                batch,
                row_number=int(row_number),
                field=None,
                level="error",
                code="file.row_short",
                message=f"第 {row_number} 行字段数量少于表头，不能安全导入",
            )
        )
    if source_metadata.get("unnamed_columns"):
        issues.append(
            import_validation.issue(
                batch,
                row_number=1,
                field=None,
                level="error",
                code="file.unnamed_header",
                message="表头存在空列名，请补齐列名后重新上传",
            )
        )
    mapped_fields = {
        value for value in batch.mapping.values() if value in schema.field_names
    }
    unmapped = sorted(set(schema.required_fields) - mapped_fields)
    for missing in unmapped:
        issues.append(
            import_validation.issue(
                batch,
                row_number=1,
                field=missing,
                level="error",
                code="mapping.required",
                message=f"必填字段未映射：{missing}",
            )
        )
    related: dict[str, Any] = {}
    # Without the identifying columns nothing below can be checked meaningfully,
    # so report the mapping gap instead of one bogus error per row.
    if not unmapped and not mapping_error:
        rows = mapped_rows(batch)
        issues.extend(import_validation.check_duplicate_identity(schema, batch, rows))
        issues.extend(import_validation.check_row_values(schema, batch, rows))
        validator = import_validation.TYPE_VALIDATORS.get(batch.import_type)
        if validator is not None:
            extra, related = validator(db, batch, rows)
            issues.extend(extra)
    db.add_all(issues)
    error_count = sum(1 for item in issues if item.level == "error")
    pending_count = sum(1 for item in issues if item.level == "pending")
    # Pending items are explicit confirmation gates owned by the commit route;
    # keep the batch technically validated so the route can commit it only
    # after the caller supplies the confirmation header.
    batch.status = "invalid" if error_count else "validated"
    # Preserve upload-time parse metadata; revalidation must not lose it.
    preserved = {
        key: value for key, value in (batch.summary or {}).items() if key == "source"
    }
    batch.summary = {
        **preserved,
        "rows": len(batch.rows),
        "errors": error_count,
        "warnings": sum(1 for item in issues if item.level == "warning"),
        "pending": pending_count,
        "related": related,
    }
    db.flush()
    return issues


def commit_batch(db: Session, batch: ImportBatch, actor_id: str) -> dict[str, int]:
    if batch.status != "validated":
        raise DomainError(
            "import.not_validated",
            "导入尚未通过校验",
            status=409,
            detail="请先修复错误并重新执行数据检查。",
        )
    rows = mapped_rows(batch)
    created = 0
    updated = 0
    school_id = batch.school_id
    # Each import branch assigns a different ORM entity to this local. Keeping the
    # variable explicitly dynamic avoids coupling otherwise independent templates.
    item: Any
    existing: dict[str, Any]

    def result(was_created: bool) -> None:
        nonlocal created, updated
        if was_created:
            created += 1
        else:
            updated += 1

    if batch.import_type == "teachers":
        slots = import_validation.term_slots(db, batch)
        subjects = {
            item.code: item
            for item in db.scalars(select(Subject).where(Subject.school_id == school_id))
        }
        created_subjects: list[str] = []
        existing = {
            item.employee_no: item
            for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
        }
        teaching_classes = {
            item.name: item
            for item in db.scalars(
                select(TeachingClass).where(
                    TeachingClass.school_id == school_id,
                    TeachingClass.term_id == batch.term_id,
                )
            )
        }
        for row in rows:
            employee_no = str(row["employee_no"]).strip()
            item = existing.get(employee_no)
            was_created = item is None
            if item is None:
                item = Teacher(school_id=school_id, employee_no=employee_no)
                db.add(item)
            code, subject_name = subject_code(row.get("subject_code"))
            if code is None:
                raise DomainError(
                    "import.reference_missing",
                    "教师学科无法识别",
                    detail=f"第 {row.get('__row__')} 行：{row.get('subject_code')}",
                )
            item.name = str(row["name"]).strip()
            item.subject_code = code
            if code not in subjects:
                # Canonical code with no configured row yet; the preview listed it.
                new_subject = Subject(
                    school_id=school_id,
                    code=code,
                    name=subject_name or code,
                    importance_tier="C",
                )
                db.add(new_subject)
                subjects[code] = new_subject
                created_subjects.append(code)
            grade = str(row.get("grade") or "").strip()
            if grade:
                item.grade_ids = [grade]
            capacity = parse_non_negative_int(row.get("weekly_capacity"))
            if capacity is not None:
                item.weekly_capacity = capacity
            # Declared workload is recorded but never used as a scheduling cap.
            item.declared_weekly_periods = parse_non_negative_int(
                row.get("declared_weekly_periods")
            )
            item.max_daily_periods = parse_non_negative_int(row.get("max_daily_periods"))
            item.max_consecutive_periods = parse_non_negative_int(
                row.get("max_consecutive_periods")
            )
            allow_double = parse_boolean(row.get("allow_double_period"))
            item.allow_double_period = True if allow_double is None else allow_double
            item.unavailable_slots = resolve_slots(
                split_list(row.get("unavailable_slots")), slots
            ).keys
            item.preferred_slots = resolve_slots(
                split_list(row.get("preferred_slots")), slots
            ).keys
            item.source_profile = _source_profile(
                batch,
                row,
                {
                    "gender": row.get("gender"),
                    "grade": grade,
                    "position": row.get("position"),
                    "employment_status": row.get("employment_status"),
                    "professional_title": row.get("professional_title"),
                    "years_of_service": parse_non_negative_int(row.get("years_of_service")),
                    "head_teacher_class": row.get("head_teacher_class"),
                    # Kept verbatim: unknown teaching classes must never be
                    # silently turned into admin classes.
                    "teaching_class_refs": split_list(row.get("teaching_class_refs")),
                    "collective_preparation_group": row.get("collective_preparation_group"),
                    "declared_weekly_periods_raw": row.get("declared_weekly_periods"),
                    "special_notes": row.get("special_notes"),
                },
            )
            # A teacher roster may mention teaching classes without containing
            # enough data to create them.  Link only an existing class whose
            # subject matches and whose teacher is unset or already this
            # teacher; leave all other references in source_profile for the
            # explicit pending review instead of overwriting a relationship.
            if teaching_classes:
                db.flush()
                for class_name in split_list(row.get("teaching_class_refs")):
                    teaching_class = teaching_classes.get(class_name)
                    if (
                        teaching_class is not None
                        and teaching_class.subject_id == subjects[code].id
                        and teaching_class.teacher_id in (None, item.id)
                    ):
                        if teaching_class.teacher_id != item.id:
                            teaching_class.teacher_id = item.id
                            teaching_class.revision = (teaching_class.revision or 0) + 1
            item.revision = (item.revision or 0) + (0 if was_created else 1)
            result(was_created)
        # Link head teachers already declared against classes created earlier.
        _link_head_teachers(db, school_id, batch.term_id)
        if created_subjects:
            batch.summary = {
                **(batch.summary or {}),
                "created_subjects": sorted(set(created_subjects)),
            }

    elif batch.import_type == "rooms":
        existing = {
            item.name: item for item in db.scalars(select(Room).where(Room.school_id == school_id))
        }
        for row in rows:
            name = str(row["name"]).strip()
            item = existing.get(name)
            was_created = item is None
            if item is None:
                item = Room(school_id=school_id, name=name, capacity=1)
                db.add(item)
            item.room_type = str(row.get("room_type") or "普通教室")
            item.capacity = int(row["capacity"])
            item.allows_walking = str(row.get("allows_walking", "是")).lower() not in {
                "否",
                "false",
                "0",
            }
            item.unavailable_slots = _split(row.get("unavailable_slots"))
            item.revision = (item.revision or 0) + (0 if was_created else 1)
            result(was_created)

    elif batch.import_type == "admin_classes":
        teachers = {
            item.employee_no: item
            for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
        }
        rooms = {
            item.name: item for item in db.scalars(select(Room).where(Room.school_id == school_id))
        }
        existing = {
            item.name: item
            for item in db.scalars(
                select(AdminClass).where(
                    AdminClass.school_id == school_id,
                    AdminClass.term_id == batch.term_id,
                )
            )
        }
        for row in rows:
            name = str(row["name"]).strip()
            item = existing.get(name)
            was_created = item is None
            if item is None:
                item = AdminClass(school_id=school_id, term_id=batch.term_id, name=name, grade="")
                db.add(item)
            item.grade = str(row["grade"]).strip()
            item.class_type = str(row.get("class_type") or "普通班")
            item.student_count = int(row.get("student_count") or 0)
            item.head_teacher_id = getattr(
                teachers.get(str(row.get("head_teacher_no") or "")), "id", None
            )
            item.fixed_room_id = getattr(
                rooms.get(str(row.get("fixed_room_name") or "")), "id", None
            )
            item.revision = (item.revision or 0) + (0 if was_created else 1)
            result(was_created)

    elif batch.import_type == "students":
        classes = {
            item.name: item
            for item in db.scalars(
                select(AdminClass).where(
                    AdminClass.school_id == school_id,
                    AdminClass.term_id == batch.term_id,
                )
            )
        }
        existing = {
            item.student_no: item
            for item in db.scalars(select(Student).where(Student.school_id == school_id))
        }
        class_counts: dict[str, int] = {}
        for row in rows:
            student_no = str(row["student_no"]).strip()
            class_name = str(row["admin_class_name"]).strip()
            admin_class = classes.get(class_name)
            if admin_class is None:
                # Admin classes are derived from the roster and committed with it.
                admin_class = AdminClass(
                    school_id=school_id,
                    term_id=batch.term_id,
                    name=class_name,
                    grade=str(row.get("grade") or "").strip(),
                    class_type="普通班",
                )
                db.add(admin_class)
                db.flush()
                classes[class_name] = admin_class
            class_counts[class_name] = class_counts.get(class_name, 0) + 1
            item = existing.get(student_no)
            was_created = item is None
            if item is None:
                item = Student(
                    school_id=school_id,
                    student_no=student_no,
                    name="",
                    admin_class_id=admin_class.id,
                )
                db.add(item)
            item.name = str(row["name"]).strip()
            item.admin_class_id = admin_class.id
            codes, _ = import_validation.selection_from_row(row)
            item.selection = [code for code in codes if code]
            item.special_tags = _student_tags(row)
            item.source_profile = _source_profile(
                batch,
                row,
                {
                    "gender": row.get("gender"),
                    "grade": row.get("grade"),
                    "student_type": row.get("student_type"),
                    "art_student": row.get("art_student"),
                    "first_choice": row.get("first_choice"),
                    "second_choice_1": row.get("second_choice_1"),
                    "second_choice_2": row.get("second_choice_2"),
                    "subject_combination": row.get("subject_combination"),
                    "special_notes": row.get("special_notes"),
                },
            )
            item.revision = (item.revision or 0) + (0 if was_created else 1)
            result(was_created)
        for name, count in class_counts.items():
            admin_class = classes.get(name)
            if admin_class is not None and not admin_class.student_count:
                admin_class.student_count = count
        _link_head_teachers(db, school_id, batch.term_id)

    elif batch.import_type == "teaching_classes":
        subjects = {
            item.code: item
            for item in db.scalars(select(Subject).where(Subject.school_id == school_id))
        }
        teachers = {
            item.employee_no: item
            for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
        }
        rooms = {
            item.name: item for item in db.scalars(select(Room).where(Room.school_id == school_id))
        }
        walking_groups = {
            item.code: item
            for item in db.scalars(
                select(WalkingGroup).where(
                    WalkingGroup.school_id == school_id,
                    WalkingGroup.term_id == batch.term_id,
                )
            )
        }
        existing = {
            item.name: item
            for item in db.scalars(
                select(TeachingClass).where(
                    TeachingClass.school_id == school_id,
                    TeachingClass.term_id == batch.term_id,
                )
            )
        }
        for row in rows:
            name = str(row["name"]).strip()
            subject = subjects.get(str(row["subject_code"]).strip())
            if subject is None:
                raise DomainError(
                    "import.reference_missing",
                    "教学班引用的科目不存在",
                    detail=f"科目代码：{row['subject_code']}",
                )
            item = existing.get(name)
            was_created = item is None
            if item is None:
                item = TeachingClass(
                    school_id=school_id,
                    term_id=batch.term_id,
                    name=name,
                    grade=str(row["grade"]),
                    subject_id=subject.id,
                )
                db.add(item)
            item.grade = str(row["grade"])
            item.subject_id = subject.id
            item.teacher_id = getattr(teachers.get(str(row.get("teacher_no") or "")), "id", None)
            item.room_id = getattr(rooms.get(str(row.get("room_name") or "")), "id", None)
            item.max_size = int(row.get("max_size") or 56)
            item.weekly_lessons = int(row.get("weekly_lessons") or 0)
            item.walking_group_id = getattr(
                walking_groups.get(str(row.get("walking_group_code") or "")), "id", None
            )
            item.revision = (item.revision or 0) + (0 if was_created else 1)
            result(was_created)

    elif batch.import_type == "teaching_class_memberships":
        teaching_classes = {
            item.name: item
            for item in db.scalars(
                select(TeachingClass).where(
                    TeachingClass.school_id == school_id,
                    TeachingClass.term_id == batch.term_id,
                )
            )
        }
        students = {
            item.student_no: item
            for item in db.scalars(select(Student).where(Student.school_id == school_id))
        }
        for row in rows:
            teaching_class = teaching_classes.get(str(row["teaching_class_name"]).strip())
            student = students.get(str(row["student_no"]).strip())
            if teaching_class is None or student is None:
                raise DomainError(
                    "import.reference_missing",
                    "教学班成员引用不存在",
                    detail=f"教学班 {row['teaching_class_name']}，学号 {row['student_no']}",
                )
            exists = db.scalar(
                select(TeachingClassMembership.id).where(
                    TeachingClassMembership.teaching_class_id == teaching_class.id,
                    TeachingClassMembership.student_id == student.id,
                )
            )
            if not exists:
                db.add(
                    TeachingClassMembership(
                        school_id=school_id,
                        teaching_class_id=teaching_class.id,
                        student_id=student.id,
                    )
                )
                created += 1

    elif batch.import_type == "course_requirements":
        subject_rows = list(db.scalars(select(Subject).where(Subject.school_id == school_id)))
        subjects = {key: item for item in subject_rows for key in (item.code, item.name)}
        teachers = {
            item.employee_no: item
            for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
        }
        rooms = {
            item.name: item for item in db.scalars(select(Room).where(Room.school_id == school_id))
        }
        admin_classes = {
            item.name: item
            for item in db.scalars(
                select(AdminClass).where(
                    AdminClass.school_id == school_id,
                    AdminClass.term_id == batch.term_id,
                )
            )
        }
        teaching_classes = {
            item.name: item
            for item in db.scalars(
                select(TeachingClass).where(
                    TeachingClass.school_id == school_id,
                    TeachingClass.term_id == batch.term_id,
                )
            )
        }
        walking_groups = {
            item.code: item
            for item in db.scalars(
                select(WalkingGroup).where(
                    WalkingGroup.school_id == school_id,
                    WalkingGroup.term_id == batch.term_id,
                )
            )
        }
        existing_requirements = {
            (item.subject_id, item.target_type, item.target_id, item.teacher_id): item
            for item in db.scalars(
                select(CourseRequirement).where(
                    CourseRequirement.school_id == school_id,
                    CourseRequirement.term_id == batch.term_id,
                )
            )
        }
        for row in rows:
            subject = subjects.get(str(row["subject_code"]).strip())
            teacher = teachers.get(str(row["teacher_no"]).strip())
            target_type_text = str(row["target_type"]).strip()
            target_type = (
                "teaching_class"
                if target_type_text in {"教学班", "teaching_class"}
                else "admin_class"
            )
            target = (
                teaching_classes.get(str(row["target_name"]).strip())
                if target_type == "teaching_class"
                else admin_classes.get(str(row["target_name"]).strip())
            )
            if subject is None or teacher is None or target is None:
                raise DomainError(
                    "import.reference_missing",
                    "课程课时引用的数据不存在",
                    detail=(
                        f"科目 {row['subject_code']}，教师 {row['teacher_no']}，"
                        f"目标 {row['target_name']}"
                    ),
                )
            room = rooms.get(str(row.get("room_name") or "").strip())
            walking_group = walking_groups.get(str(row.get("walking_group_code") or "").strip())
            key = (subject.id, target_type, target.id, teacher.id)
            requirement = existing_requirements.get(key)
            was_created = requirement is None
            if requirement is None:
                requirement = CourseRequirement(
                    school_id=school_id,
                    term_id=batch.term_id,
                    subject_id=subject.id,
                    target_type=target_type,
                    target_id=target.id,
                    teacher_id=teacher.id,
                )
                db.add(requirement)
                existing_requirements[key] = requirement
            requirement.room_id = room.id if room else None
            requirement.weekly_lessons = int(row["weekly_lessons"])
            requirement.duration = int(row.get("duration") or 1)
            requirement.walking_group_id = walking_group.id if walking_group else None
            requirement.revision = (requirement.revision or 0) + (0 if was_created else 1)
            result(was_created)

    elif batch.import_type == "teacher_unavailable":
        teachers = {
            item.employee_no: item
            for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
        }
        for row in rows:
            teacher = teachers.get(str(row["teacher_no"]).strip())
            if teacher is None:
                raise DomainError(
                    "import.reference_missing",
                    "教师工号不存在",
                    detail=str(row["teacher_no"]),
                )
            teacher.unavailable_slots = _split(row["slots"])
            teacher.revision += 1
            updated += 1

    elif batch.import_type in {"collective_preparation", "fixed_activities"}:
        for row in rows:
            scope: dict[str, Any]
            parameters: dict[str, Any]
            if batch.import_type == "collective_preparation":
                scope = {
                    "type": "teacher_group",
                    "grade": str(row["grade"]),
                    "subject_code": str(row["subject_code"]),
                }
                parameters = {"slots": _split(row["slots"])}
                rule_type = "resource_unavailable"
            else:
                scope = {"type": "activity", "value": str(row["scope"])}
                parameters = {"slot": str(row["slot"]), "name": str(row["name"])}
                rule_type = "fixed_time"
            db.add(
                RuleRecord(
                    school_id=school_id,
                    term_id=batch.term_id,
                    rule_type=rule_type,
                    scope=scope,
                    hardness="hard",
                    parameters=parameters,
                    created_by=actor_id,
                    updated_by=actor_id,
                )
            )
            created += 1

    else:
        raise DomainError("import.unsupported_type", "该导入类型尚不支持正式提交")

    batch.status = "committed"
    batch.summary = {**batch.summary, "created": created, "updated": updated}
    return {"created": created, "updated": updated}
