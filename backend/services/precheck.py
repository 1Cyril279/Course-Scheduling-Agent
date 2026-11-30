from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Period,
    Room,
    RuleRecord,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
    Term,
    WalkingGroup,
)
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.services.schedule_config import assigned_periods, published_config


def issue(
    level: str,
    code: str,
    title: str,
    detail: str,
    *,
    related_entities: list[dict[str, Any]] | None = None,
    remediation: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "level": level,
        "code": code,
        "title": title,
        "detail": detail,
        "related_entities": related_entities or [],
        "remediation": remediation or [],
    }


def calculate_readiness(
    db: Session,
    school_id: str,
    term_id: str,
    *,
    grade_scope: set[str] | None = None,
) -> dict[str, Any]:
    term = db.scalar(select(Term).where(Term.id == term_id, Term.school_id == school_id))
    if term is None:
        return {
            "score": 0,
            "can_schedule": False,
            "metrics": [],
            "issues": [issue("error", "term.not_found", "学期不存在", "无法检查指定学期。")],
        }
    issues: list[dict[str, Any]] = []
    teachers = list(db.scalars(select(Teacher).where(Teacher.school_id == school_id)))
    classes = list(
        db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == school_id,
                AdminClass.term_id == term_id,
                *((AdminClass.grade.in_(grade_scope),) if grade_scope is not None else ()),
            )
        )
    )
    rooms = list(db.scalars(select(Room).where(Room.school_id == school_id)))
    subjects = list(db.scalars(select(Subject).where(Subject.school_id == school_id)))
    config = published_config(db, school_id, term_id)
    configured_slots: list[dict[str, Any]] = []
    periods: list[Period] = []
    if config is None:
        issues.append(
            issue(
                "error",
                "schedule_config.unpublished",
                "本学期还没有已发布作息",
                "自动排课前必须先在排课数据中发布作息。",
                remediation=["创建并发布作息配置"],
            )
        )
    else:
        configured_slots, periods = assigned_periods(db, config)
    requirements = list(
        db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == school_id,
                CourseRequirement.term_id == term_id,
            )
        )
    )
    teaching_classes = list(
        db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == school_id,
                TeachingClass.term_id == term_id,
                *((TeachingClass.grade.in_(grade_scope),) if grade_scope is not None else ()),
            )
        )
    )
    walking_groups = list(
        db.scalars(
            select(WalkingGroup).where(
                WalkingGroup.school_id == school_id,
                WalkingGroup.term_id == term_id,
                *((WalkingGroup.grade.in_(grade_scope),) if grade_scope is not None else ()),
            )
        )
    )
    if grade_scope is not None:
        target_ids = {item.id for item in classes} | {item.id for item in teaching_classes}
        requirements = [item for item in requirements if item.target_id in target_ids]
        teacher_ids = {item.teacher_id for item in requirements}
        teachers = [item for item in teachers if item.id in teacher_ids]

    missing_groups: list[str] = []
    if not teachers:
        missing_groups.append("教师")
    if not classes:
        missing_groups.append("行政班")
    if not rooms:
        missing_groups.append("教室")
    if not subjects:
        missing_groups.append("科目")
    if not periods:
        missing_groups.append("作息节次")
    if not requirements:
        missing_groups.append("课程课时")
    if missing_groups:
        issues.append(
            issue(
                "error",
                "data.missing",
                "基础排课数据不完整",
                f"缺少：{'、'.join(missing_groups)}。",
                remediation=["前往基础数据或 Excel 导入中心补充数据"],
            )
        )

    teacher_loads: Counter[str] = Counter()
    for requirement in requirements:
        if not (requirement.resource_options or {}).get("teacher_ids"):
            teacher_loads[requirement.teacher_id] += requirement.weekly_lessons
        if (
            requirement.weekly_lessons < 1
            or requirement.duration < 1
            or requirement.weekly_lessons % requirement.duration
        ):
            issues.append(
                issue(
                    "error",
                    "course.lesson_pattern",
                    "课时组合不合法",
                    f"{requirement.id}的周总节数与单次时长不一致",
                )
            )
        teacher = next((item for item in teachers if item.id == requirement.teacher_id), None)
        room = next((item for item in rooms if item.id == requirement.room_id), None)
        if teacher is None:
            issues.append(
                issue(
                    "error",
                    "requirement.teacher_missing",
                    "课程缺少有效任课教师",
                    f"课程需求 {requirement.id} 引用的教师不存在。",
                    related_entities=[{"type": "course_requirement", "id": requirement.id}],
                )
            )
        if requirement.room_id and room is None:
            issues.append(
                issue(
                    "error",
                    "requirement.room_missing",
                    "课程引用的教室不存在",
                    f"课程需求 {requirement.id} 的教室已被删除。",
                    related_entities=[{"type": "course_requirement", "id": requirement.id}],
                )
            )
    teaching_day_count = len({int(slot["day"]) for slot in configured_slots}) or 1
    for teacher in teachers:
        load = teacher_loads[teacher.id]
        if teacher.weekly_capacity and load > teacher.weekly_capacity:
            issues.append(
                issue(
                    "error",
                    "teacher.over_capacity",
                    f"{teacher.name} 的周课时超过上限",
                    f"需要安排 {load} 节，但设置上限为 {teacher.weekly_capacity} 节。",
                    related_entities=[{"type": "teacher", "id": teacher.id}],
                    remediation=["调整任课关系", "提高教师周课时上限"],
                )
            )
        elif not teacher.weekly_capacity and load:
            # An absent cap cannot be verified, so scheduling must not start.
            issues.append(
                issue(
                    "error",
                    "teacher.capacity_unknown",
                    f"{teacher.name} 未设置周课时上限",
                    f"需要安排 {load} 节，但没有周课时上限，无法校验是否超载。",
                    related_entities=[{"type": "teacher", "id": teacher.id}],
                    remediation=[
                        "补充教师周课时上限",
                        "在导入名单中提供周课时上限列",
                    ],
                )
            )
        usable = len(configured_slots) - len(teacher.unavailable_slots)
        if teacher.max_daily_periods:
            usable = min(usable, teacher.max_daily_periods * teaching_day_count)
        if load > usable:
            issues.append(
                issue(
                    "error",
                    "teacher.insufficient_slots",
                    f"{teacher.name} 的可用时段不足",
                    f"需要安排 {load} 节，但最多只有 {usable} 个可用时段。",
                    related_entities=[{"type": "teacher", "id": teacher.id}],
                    remediation=["减少教师不可排时间", "调整任课教师", "放宽每日课时上限"],
                )
            )

    membership_counts: dict[str, int] = {
        row[0]: row[1]
        for row in db.execute(
            select(
                TeachingClassMembership.teaching_class_id,
                func.count(TeachingClassMembership.id),
            )
            .where(TeachingClassMembership.school_id == school_id)
            .group_by(TeachingClassMembership.teaching_class_id)
        ).all()
    }
    for teaching_class in teaching_classes:
        count = int(membership_counts.get(teaching_class.id, 0))
        if teaching_class.teacher_id is None:
            issues.append(
                issue(
                    "error",
                    "teaching_class.teacher_missing",
                    f"{teaching_class.name} 未分配教师",
                    "教学班必须先分配任课教师。",
                    related_entities=[{"type": "teaching_class", "id": teaching_class.id}],
                    remediation=["分配任课教师"],
                )
            )
        if teaching_class.room_id is None:
            issues.append(
                issue(
                    "error",
                    "teaching_class.room_missing",
                    f"{teaching_class.name} 未分配教室",
                    "教学班必须拥有满足容量的教室。",
                    related_entities=[{"type": "teaching_class", "id": teaching_class.id}],
                    remediation=["分配教室"],
                )
            )
        room = next((item for item in rooms if item.id == teaching_class.room_id), None)
        if count > teaching_class.max_size or (room and count > room.capacity):
            issues.append(
                issue(
                    "error",
                    "teaching_class.capacity",
                    f"{teaching_class.name} 超过容量",
                    f"当前 {count} 人，教学班上限 {teaching_class.max_size} 人"
                    + (f"，教室容量 {room.capacity} 人。" if room else "。"),
                    related_entities=[{"type": "teaching_class", "id": teaching_class.id}],
                    remediation=["调整学生分班", "更换更大教室"],
                )
            )

    class_subject_memberships: dict[tuple[str, str], list[str]] = defaultdict(list)
    membership_rows = db.execute(
        select(
            TeachingClassMembership.student_id,
            TeachingClass.id,
            TeachingClass.subject_id,
        )
        .join(
            TeachingClass,
            TeachingClass.id == TeachingClassMembership.teaching_class_id,
        )
        .where(
            TeachingClassMembership.school_id == school_id,
            TeachingClass.term_id == term_id,
            *((TeachingClass.grade.in_(grade_scope),) if grade_scope is not None else ()),
        )
    ).all()
    for student_id, teaching_class_id, subject_id in membership_rows:
        class_subject_memberships[(student_id, subject_id)].append(teaching_class_id)
    duplicate_count = sum(
        1 for class_ids in class_subject_memberships.values() if len(class_ids) > 1
    )
    if duplicate_count:
        issues.append(
            issue(
                "error",
                "student.duplicate_subject_class",
                "学生重复加入同科教学班",
                f"共有 {duplicate_count} 名学生重复加入同一科目的多个教学班。",
                remediation=["前往教学班分班工作台修复重复成员"],
            )
        )

    for walking_group in walking_groups:
        members = [item for item in teaching_classes if item.walking_group_id == walking_group.id]
        if len(members) < 2:
            issues.append(
                issue(
                    "error",
                    "walking_group.insufficient_classes",
                    f"{walking_group.name} 的教学班不足",
                    "同步走班组至少需要两个教学班。",
                    related_entities=[{"type": "walking_group", "id": walking_group.id}],
                )
            )
        lesson_counts = {item.weekly_lessons for item in members}
        if len(lesson_counts) > 1:
            issues.append(
                issue(
                    "error",
                    "walking_group.lesson_mismatch",
                    f"{walking_group.name} 的周课时不一致",
                    "同步组内教学班必须拥有相同的同步次数。",
                    related_entities=[{"type": "walking_group", "id": walking_group.id}],
                )
            )

    registry = RuleRegistry.default()
    slot_keys = [str(item["key"]) for item in configured_slots]
    requirement_by_id = {item.id: item for item in requirements}
    for record in db.scalars(
        select(RuleRecord).where(
            RuleRecord.school_id == school_id,
            RuleRecord.term_id == term_id,
            RuleRecord.enabled.is_(True),
        )
    ):
        rule_grade = record.scope.get("grade") or (
            record.scope.get("value") if record.scope.get("type") == "grade" else None
        )
        if grade_scope is not None and rule_grade not in {None, *grade_scope}:
            continue
        definition = RuleDefinition(
            id=record.id,
            rule_type=record.rule_type,
            schema_version=record.schema_version,
            scope=record.scope,
            hardness=record.hardness,
            weight_level=record.weight_level,
            parameters=record.parameters,
            enabled=record.enabled,
            effective_from=record.effective_from,
            effective_to=record.effective_to,
        )
        try:
            errors = registry.validate(definition)
            handler_issues = registry.handler_for(definition).precheck(
                definition, {"slot_keys": slot_keys}
            )
        except ValueError as exc:
            errors = [str(exc)]
            handler_issues = []
        for message in errors:
            issues.append(
                issue(
                    "error",
                    "rule.invalid",
                    "规则配置无效",
                    message,
                    related_entities=[{"type": "rule", "id": record.id}],
                )
            )
        if record.rule_type == "consecutive" and "block_length" in record.parameters:
            expected = int(record.parameters["block_length"]) * int(
                record.parameters["block_occurrences_per_week"]
            ) + int(record.parameters["single_occurrences_per_week"])
            for requirement_id in record.scope.get("requirement_ids", []):
                matched_requirement = requirement_by_id.get(str(requirement_id))
                if (
                    matched_requirement is not None
                    and matched_requirement.weekly_lessons != expected
                ):
                    issues.append(
                        issue(
                            "error",
                            "rule.consecutive_load_mismatch",
                            "连堂次数与课程周课时不一致",
                            f"课程周课时为{matched_requirement.weekly_lessons}节，"
                            f"连堂和单节合计为{expected}节。",
                            related_entities=[
                                {
                                    "type": "course_requirement",
                                    "id": matched_requirement.id,
                                },
                                {"type": "rule", "id": record.id},
                            ],
                            remediation=["调整连堂次数或课程周课时"],
                        )
                    )
        for handler_issue in handler_issues:
            issues.append(
                issue(
                    handler_issue.level,
                    handler_issue.code,
                    handler_issue.title,
                    handler_issue.detail,
                    related_entities=list(handler_issue.related_entities),
                    remediation=list(handler_issue.remediation),
                )
            )

    base_total = 6
    base_complete = base_total - len(missing_groups)
    data_value = round(max(0, base_complete) / base_total * 100)
    walking_errors = sum(
        1 for item in issues if item["code"].startswith(("walking_group", "student."))
    )
    rule_errors = sum(1 for item in issues if item["code"].startswith("rule."))
    resource_errors = sum(
        1
        for item in issues
        if item["code"].startswith(("teacher.", "teaching_class.", "requirement."))
    )
    metrics: list[dict[str, Any]] = [
        {
            "key": "base_data",
            "label": "基础数据",
            "value": data_value,
            "status": "ok" if data_value == 100 else "error",
            "detail": "教师、班级、课程、教室和作息",
        },
        {
            "key": "walking",
            "label": "走班配置",
            "value": max(0, 100 - walking_errors * 20),
            "status": "ok" if walking_errors == 0 else "error",
            "detail": f"{walking_errors} 个必须修复的问题",
        },
        {
            "key": "rules",
            "label": "约束配置",
            "value": max(0, 100 - rule_errors * 20),
            "status": "ok" if rule_errors == 0 else "error",
            "detail": f"{rule_errors} 条无效规则",
        },
        {
            "key": "resources",
            "label": "资源可行性",
            "value": max(0, 100 - resource_errors * 10),
            "status": "ok" if resource_errors == 0 else "error",
            "detail": f"{resource_errors} 个资源问题",
        },
    ]
    score = round(sum(int(metric["value"]) for metric in metrics) / len(metrics))
    hard_errors = [item for item in issues if item["level"] == "error"]
    return {
        "score": score,
        "can_schedule": not hard_errors,
        "metrics": metrics,
        "issues": issues,
    }
