from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Period,
    Room,
    RuleRecord,
    ScheduleEntry,
    ScheduleVersion,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    Term,
    User,
    UserSession,
    WalkingGroup,
)
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.services.timetable import validate_version


def _issue(
    category: str,
    entity_type: str,
    entity_id: str,
    detail: str,
) -> dict[str, str]:
    return {
        "category": category,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "detail": detail,
    }


def _same_scope(
    db: Session,
    *,
    school_id: str,
    term_id: str | None,
    model: type[Any],
    object_id: str | None,
) -> bool:
    if not object_id:
        return True
    target = db.get(model, object_id)
    return bool(
        target
        and getattr(target, "school_id", None) == school_id
        and (
            term_id is None
            or not hasattr(target, "term_id")
            or getattr(target, "term_id", None) == term_id
        )
    )


def _reference_issues(db: Session, school_id: str) -> Iterable[dict[str, str]]:
    for admin_class in db.scalars(select(AdminClass).where(AdminClass.school_id == school_id)):
        for label, model, object_id in (
            ("班主任", Teacher, admin_class.head_teacher_id),
            ("固定教室", Room, admin_class.fixed_room_id),
        ):
            if not _same_scope(
                db,
                school_id=school_id,
                term_id=None,
                model=model,
                object_id=object_id,
            ):
                yield _issue(
                    "cross_scope_reference",
                    "admin_class",
                    admin_class.id,
                    f"{label}引用不存在或属于其他学校",
                )

    for student in db.scalars(select(Student).where(Student.school_id == school_id)):
        if not _same_scope(
            db,
            school_id=school_id,
            term_id=None,
            model=AdminClass,
            object_id=student.admin_class_id,
        ):
            yield _issue(
                "cross_scope_reference",
                "student",
                student.id,
                "行政班引用不存在或属于其他学校",
            )

    for teaching_class in db.scalars(
        select(TeachingClass).where(TeachingClass.school_id == school_id)
    ):
        teaching_references: tuple[tuple[str, type[Any], str | None, str | None], ...] = (
            ("科目", Subject, teaching_class.subject_id, None),
            ("教师", Teacher, teaching_class.teacher_id, None),
            ("教室", Room, teaching_class.room_id, None),
            ("走班组", WalkingGroup, teaching_class.walking_group_id, teaching_class.term_id),
        )
        for label, reference_model, object_id, term_id in teaching_references:
            if not _same_scope(
                db,
                school_id=school_id,
                term_id=term_id,
                model=reference_model,
                object_id=object_id,
            ):
                yield _issue(
                    "cross_scope_reference",
                    "teaching_class",
                    teaching_class.id,
                    f"{label}引用不存在、跨学校或跨学期",
                )

    for requirement in db.scalars(
        select(CourseRequirement).where(CourseRequirement.school_id == school_id)
    ):
        target_model = AdminClass if requirement.target_type == "admin_class" else TeachingClass
        requirement_references: tuple[tuple[str, type[Any], str | None, str | None], ...] = (
            ("课程目标", target_model, requirement.target_id, requirement.term_id),
            ("科目", Subject, requirement.subject_id, None),
            ("教师", Teacher, requirement.teacher_id, None),
            ("教室", Room, requirement.room_id, None),
            ("走班组", WalkingGroup, requirement.walking_group_id, requirement.term_id),
        )
        for label, reference_model, object_id, term_id in requirement_references:
            if not _same_scope(
                db,
                school_id=school_id,
                term_id=term_id,
                model=reference_model,
                object_id=object_id,
            ):
                yield _issue(
                    "cross_scope_reference",
                    "course_requirement",
                    requirement.id,
                    f"{label}引用不存在、跨学校或跨学期",
                )

    versions = {
        item.id: item
        for item in db.scalars(
            select(ScheduleVersion).where(ScheduleVersion.school_id == school_id)
        )
    }
    for entry in db.scalars(select(ScheduleEntry).where(ScheduleEntry.school_id == school_id)):
        version = versions.get(entry.version_id)
        term_id = version.term_id if version else None
        if entry.target_type not in {"admin_class", "teaching_class"}:
            yield _issue(
                "cross_scope_reference",
                "schedule_entry",
                entry.id,
                "课程目标类型无效",
            )
            continue
        target_model = AdminClass if entry.target_type == "admin_class" else TeachingClass
        entry_references: tuple[tuple[str, type[Any], str | None, str | None], ...] = (
            ("课表版本", ScheduleVersion, entry.version_id, None),
            ("课程要求", CourseRequirement, entry.requirement_id, term_id),
            ("节次", Period, entry.period_id, term_id),
            ("教师", Teacher, entry.teacher_id, None),
            ("课程目标", target_model, entry.target_id, term_id),
            ("教室", Room, entry.room_id, None),
            ("走班组", WalkingGroup, entry.walking_group_id, term_id),
        )
        for label, reference_model, object_id, reference_term_id in entry_references:
            if not _same_scope(
                db,
                school_id=school_id,
                term_id=reference_term_id,
                model=reference_model,
                object_id=object_id,
            ):
                yield _issue(
                    "cross_scope_reference",
                    "schedule_entry",
                    entry.id,
                    f"{label}引用不存在、跨学校或跨学期",
                )

    for session in db.scalars(select(UserSession).where(UserSession.school_id == school_id)):
        user = db.get(User, session.user_id)
        if user is None or user.school_id != school_id:
            yield _issue(
                "cross_scope_reference",
                "user_session",
                session.id,
                "会话引用了不存在或其他学校的用户",
            )


def audit_school_data(db: Session, school_id: str) -> dict[str, Any]:
    issues = list(_reference_issues(db, school_id))
    terms = {item.id: item for item in db.scalars(select(Term).where(Term.school_id == school_id))}
    registry = RuleRegistry.default()
    for rule in db.scalars(select(RuleRecord).where(RuleRecord.school_id == school_id)):
        term = terms.get(rule.term_id)
        try:
            errors = registry.validate(
                RuleDefinition(
                    id=rule.id,
                    rule_type=rule.rule_type,
                    schema_version=rule.schema_version,
                    scope=rule.scope,
                    hardness=rule.hardness,
                    weight_level=rule.weight_level,
                    parameters=rule.parameters,
                    enabled=rule.enabled,
                    effective_from=rule.effective_from,
                    effective_to=rule.effective_to,
                )
            )
        except ValueError as exc:
            errors = [str(exc)]
        if term is None:
            errors.append("学期不存在或属于其他学校")
        elif (rule.effective_from and rule.effective_from < term.starts_on) or (
            rule.effective_to and rule.effective_to > term.ends_on
        ):
            errors.append("规则日期超出学期范围")
        requirement_ids = {str(item) for item in rule.scope.get("requirement_ids", [])} | {
            str(item) for item in rule.parameters.get("requirement_ids", [])
        }
        for key in ("before_requirement_id", "after_requirement_id"):
            if rule.parameters.get(key):
                requirement_ids.add(str(rule.parameters[key]))
        known_requirement_ids = set(
            db.scalars(
                select(CourseRequirement.id).where(
                    CourseRequirement.school_id == school_id,
                    CourseRequirement.term_id == rule.term_id,
                    CourseRequirement.id.in_(requirement_ids),
                )
            )
        )
        if known_requirement_ids != requirement_ids:
            errors.append("规则引用了不存在、跨学校或跨学期的课程要求")
        teacher_ids = {str(item) for item in rule.scope.get("teacher_ids", [])}
        known_teacher_ids = set(
            db.scalars(
                select(Teacher.id).where(
                    Teacher.school_id == school_id,
                    Teacher.id.in_(teacher_ids),
                )
            )
        )
        if known_teacher_ids != teacher_ids:
            errors.append("规则引用了不存在或跨学校的教师")
        target_ids = {str(item) for item in rule.scope.get("target_ids", [])}
        known_target_ids = set(
            db.scalars(
                select(AdminClass.id).where(
                    AdminClass.school_id == school_id,
                    AdminClass.term_id == rule.term_id,
                    AdminClass.id.in_(target_ids),
                )
            )
        ) | set(
            db.scalars(
                select(TeachingClass.id).where(
                    TeachingClass.school_id == school_id,
                    TeachingClass.term_id == rule.term_id,
                    TeachingClass.id.in_(target_ids),
                )
            )
        )
        if known_target_ids != target_ids:
            errors.append("规则引用了不存在、跨学校或跨学期的班级")
        if errors:
            issues.append(_issue("invalid_rule", "rule", rule.id, "；".join(errors)))

    published_by_term: dict[str, list[ScheduleVersion]] = {}
    versions = list(
        db.scalars(select(ScheduleVersion).where(ScheduleVersion.school_id == school_id))
    )
    for version in versions:
        if version.state == "published":
            published_by_term.setdefault(version.term_id, []).append(version)
        if version.state in {"editing", "draft", "incomplete_draft", "published"}:
            result = validate_version(db, school_id, version.id)
            if result["hard_conflicts"]:
                issues.append(
                    _issue(
                        "published_invalid"
                        if version.state == "published"
                        else "unpublishable_draft",
                        "schedule_version",
                        version.id,
                        f"独立校验发现 {result['hard_conflicts']} 个硬冲突",
                    )
                )
    for term_versions in published_by_term.values():
        ordered = sorted(
            (item for item in term_versions if item.effective_from and item.effective_to),
            key=lambda item: item.effective_from or date.min,
        )
        for left, right in zip(ordered, ordered[1:], strict=False):
            if (
                left.effective_to is not None
                and right.effective_from is not None
                and right.effective_from <= left.effective_to
            ):
                issues.append(
                    _issue(
                        "overlapping_effective_range",
                        "schedule_version",
                        right.id,
                        f"与已发布版本 {left.id} 的生效日期重叠",
                    )
                )

    for user in db.scalars(select(User).where(User.school_id == school_id, User.role == "teacher")):
        teacher = db.get(Teacher, user.teacher_id) if user.teacher_id else None
        if teacher is None or teacher.school_id != school_id:
            issues.append(
                _issue(
                    "teacher_account_unbound",
                    "user",
                    user.id,
                    "教师账号未绑定本校教师档案",
                )
            )

    counts: dict[str, int] = {}
    for item in issues:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    return {
        "school_id": school_id,
        "ok": not issues,
        "counts": counts,
        "issues": issues,
    }
