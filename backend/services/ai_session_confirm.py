from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    AIConversionJob,
    CoursePriorityScheme,
    CourseRequirement,
    Room,
    RuleRecord,
    ScheduleConfig,
    ScheduleJob,
    SchedulePlan,
    Subject,
    Teacher,
    TeachingClass,
    Term,
)
from backend.services.ai_session_context import context_digest
from backend.services.audit import enqueue_outbox
from backend.services.precheck import calculate_readiness
from backend.services.schedule_config import (
    next_config_version,
    publish_config,
)
from backend.services.scheduling import add_job_event, create_snapshot
from backend.shared.errors import DomainError


def intake_schedule_scope(
    plan_data: dict[str, Any], scope: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Resolve the exact scope that confirmation will put on its schedule plan."""
    if scope:
        return scope
    conversation_scope = plan_data.get("schedule_scope") or {}
    if conversation_scope:
        return {
            "type": conversation_scope.get("type", "all"),
            "grades": conversation_scope.get("grades", []),
            "class_names": conversation_scope.get("class_names", []),
            "effective_from": conversation_scope.get("effective_from"),
            "effective_to": conversation_scope.get("effective_to"),
            "all_term": conversation_scope.get("all_term", False),
        }
    grades = sorted(
        {str(row.get("grade") or "") for row in plan_data.get("classes", []) if row.get("grade")}
    )
    return {"type": "grade", "grades": grades} if grades else {"type": "all"}


def _scope_date(value: Any, field: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise DomainError(
            "schedule.effective_range_invalid",
            f"排课生效日期字段{field}格式无效",
            status=409,
        ) from exc


def intake_schedule_dates(scope: dict[str, Any], term: Term) -> tuple[date, date]:
    """Resolve and validate the final scope dates using the term as each default."""
    effective_from = _scope_date(scope.get("effective_from"), "effective_from") or term.starts_on
    effective_to = _scope_date(scope.get("effective_to"), "effective_to") or term.ends_on
    if (
        effective_from < term.starts_on
        or effective_to > term.ends_on
        or effective_to < effective_from
    ):
        raise DomainError(
            "schedule.effective_range_invalid",
            "排课生效范围必须位于学期日期内",
            status=409,
        )
    return effective_from, effective_to


def confirm_intake_session(
    db: Session,
    job: AIConversionJob,
    *,
    actor_id: str,
    scope: dict[str, Any] | None = None,
    profile: str = "balanced",
    base_version_id: str | None = None,
    base_revision: int | None = None,
    preservation_mode: str | None = None,
) -> tuple[ScheduleJob, Any]:
    if job.status != "ready_for_confirmation":
        raise DomainError(
            "ai.intake_not_ready",
            "会话仍有未解决的排课信息",
            status=409,
            related_entities=job.findings,
        )
    plan_data = job.compiled_plan or {}
    if job.schema_version < 3 or plan_data.get("context_digest") != context_digest(db, job):
        raise DomainError(
            "ai.context_changed", "资料或基础数据已变化，请重新检查并确认", status=409
        )
    definition = plan_data.get("schedule_definition")
    if definition:
        config = ScheduleConfig(
            school_id=job.school_id,
            term_id=job.term_id,
            name="对话确认作息",
            version=next_config_version(db, job.term_id),
            state="draft",
            definition=definition,
            created_by=actor_id,
        )
        db.add(config)
        db.flush()
        publish_config(db, config, actor_id)
    priority_proposal = plan_data.get("course_priority_scheme")
    if priority_proposal:
        tiers = priority_proposal.get("tiers")
        if not isinstance(tiers, list) or not 2 <= len(tiers) <= 12:
            raise DomainError("ai.priority_invalid", "全校课程重要性方案需要2到12个等级")
        codes = [str(tier.get("code") or "") for tier in tiers if isinstance(tier, dict)]
        if len(codes) != len(tiers) or len(set(codes)) != len(codes) or not all(codes):
            raise DomainError("ai.priority_invalid", "全校课程重要性等级重复或为空")
        used_codes = set(
            db.scalars(select(Subject.importance_tier).where(Subject.school_id == job.school_id))
        )
        used_codes.update(
            code
            for code in db.scalars(
                select(CourseRequirement.importance_tier).where(
                    CourseRequirement.school_id == job.school_id,
                    CourseRequirement.importance_tier.is_not(None),
                )
            )
            if code
        )
        if used_codes - set(codes):
            raise DomainError(
                "ai.priority_tier_in_use",
                "全校方案仍有课程使用已移除的等级：" + "、".join(sorted(used_codes - set(codes))),
            )
        for index, tier in enumerate(tiers, 1):
            if (
                not isinstance(tier.get("weight"), int)
                or isinstance(tier.get("weight"), bool)
                or not 1 <= tier["weight"] <= 100
            ):
                raise DomainError("ai.priority_invalid", "全校课程重要性权重必须是1到100之间的整数")
            tier["rank"] = index
        scheme = db.scalar(
            select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == job.school_id)
        )
        if scheme is None:
            scheme = CoursePriorityScheme(school_id=job.school_id, tiers=tiers)
            db.add(scheme)
        else:
            scheme.tiers = tiers
            scheme.revision += 1
    subject_by_code: dict[str, Subject] = {}
    for row in plan_data.get("subjects", []):
        subject_record = db.get(Subject, row.get("existing_id")) if row.get("existing_id") else None
        if subject_record is None:
            subject_record = Subject(
                school_id=job.school_id,
                code=str(row["code"]),
                name=str(row["name"]),
                room_type=None,
            )
            db.add(subject_record)
        subject_by_code[str(row["code"])] = subject_record

    class_by_name: dict[str, Any] = {}
    for row in plan_data.get("classes", []):
        class_record = (
            db.get(
                TeachingClass if row.get("target_type") == "teaching_class" else AdminClass,
                row.get("existing_id"),
            )
            if row.get("existing_id")
            else None
        )
        if class_record is None:
            if row.get("target_type") == "teaching_class":
                raise DomainError(
                    "ai.teaching_class_missing", "选科教学班必须通过已验证编班资料建立"
                )
            class_record = AdminClass(
                school_id=job.school_id,
                term_id=job.term_id,
                name=str(row["name"]),
                grade=str(row["grade"]),
                class_type=str(row.get("class_type") or "普通班"),
                student_count=0,
            )
            db.add(class_record)
        class_by_name[str(row["name"])] = class_record

    teacher_by_no: dict[str, Teacher] = {}
    for row in plan_data.get("teachers", []):
        teacher_record = db.get(Teacher, row.get("existing_id")) if row.get("existing_id") else None
        if teacher_record is None:
            teacher_record = Teacher(
                school_id=job.school_id,
                employee_no=str(row["employee_no"]),
                name=str(row["name"]),
                subject_code=str(row["subject_code"]),
                weekly_capacity=int(row.get("weekly_capacity") or 0),
                unavailable_slots=list(row.get("unavailable_slots") or []),
                preferred_slots=list(row.get("preferred_slots") or []),
                source_profile=dict(row.get("source_profile") or {}),
            )
            db.add(teacher_record)
        teacher_record.name = str(row["name"])
        teacher_record.subject_code = str(row["subject_code"])
        if row.get("weekly_capacity") is not None:
            teacher_record.weekly_capacity = int(row["weekly_capacity"])
        if "unavailable_slots" in row:
            teacher_record.unavailable_slots = list(row["unavailable_slots"])
        if "preferred_slots" in row:
            teacher_record.preferred_slots = list(row["preferred_slots"])
        if row.get("grade"):
            teacher_record.grade_ids = list(
                dict.fromkeys([*(teacher_record.grade_ids or []), str(row["grade"])])
            )
        for field in (
            "declared_weekly_periods",
            "max_daily_periods",
            "max_consecutive_periods",
        ):
            if row.get(field) is not None:
                setattr(teacher_record, field, int(row[field]))
        if row.get("allow_double_period") is not None:
            teacher_record.allow_double_period = bool(row["allow_double_period"])
        if row.get("source_profile"):
            teacher_record.source_profile = {
                **(teacher_record.source_profile or {}),
                **dict(row["source_profile"]),
            }
        teacher_by_no[str(row["employee_no"])] = teacher_record

    room_by_name: dict[str, Room] = {
        item.name: item for item in db.scalars(select(Room).where(Room.school_id == job.school_id))
    }
    for row in plan_data.get("rooms", []):
        room_record = db.get(Room, row.get("existing_id")) if row.get("existing_id") else None
        if room_record is None:
            if row.get("capacity") is None:
                raise DomainError(
                    "ai.room_capacity_missing",
                    f"教室“{row['name']}”缺少容量",
                    status=409,
                )
            room_record = Room(
                school_id=job.school_id,
                name=str(row["name"]),
                room_type=str(row.get("room_type") or "普通教室"),
                capacity=int(row["capacity"]),
                allows_walking=bool(row.get("allows_walking", True)),
                unavailable_slots=list(row.get("unavailable_slots") or []),
            )
            db.add(room_record)
        if row.get("capacity") is not None:
            room_record.capacity = int(row["capacity"])
        room_record.room_type = str(row["room_type"])
        room_record.allows_walking = bool(row["allows_walking"])
        room_record.unavailable_slots = list(row["unavailable_slots"])
        room_by_name[str(row["name"])] = room_record
    db.flush()

    requirement_by_ref: dict[tuple[str, str], CourseRequirement] = {}
    for row in plan_data.get("courses", []):
        requirement_record = (
            db.get(CourseRequirement, row.get("existing_id")) if row.get("existing_id") else None
        )
        if requirement_record is None:
            target = class_by_name.get(str(row["class_name"]))
            subject = subject_by_code.get(str(row["subject_code"]))
            teacher = teacher_by_no.get(str(row.get("teacher_employee_no") or ""))
            if target is None or subject is None or teacher is None:
                raise DomainError(
                    "ai.reference_unresolved",
                    f"课程“{row['class_name']}{row['subject_name']}”引用未解决",
                    status=409,
                )
            room = room_by_name.get(str(row.get("room_name") or ""))
            requirement_record = CourseRequirement(
                school_id=job.school_id,
                term_id=job.term_id,
                subject_id=subject.id,
                target_type=str(row.get("target_type") or "admin_class"),
                target_id=target.id,
                teacher_id=teacher.id,
                room_id=room.id if room else None,
                weekly_lessons=int(row["weekly_lessons"]),
                duration=int(row.get("duration") or 1),
                importance_tier=row.get("importance_tier"),
                time_preferences=dict(row.get("time_preferences") or {}),
            )
            db.add(requirement_record)
        requirement_record.weekly_lessons = int(row["weekly_lessons"])
        requirement_record.duration = int(row.get("duration") or 1)
        if row.get("importance_tier"):
            requirement_record.importance_tier = str(row["importance_tier"])
        if "time_preferences" in row:
            requirement_record.time_preferences = dict(row["time_preferences"] or {})
        if row.get("teacher_employee_no") in teacher_by_no:
            requirement_record.teacher_id = teacher_by_no[row["teacher_employee_no"]].id
        if row.get("room_name") in room_by_name:
            requirement_record.room_id = room_by_name[row["room_name"]].id
        teacher_names = list(row.get("candidate_teacher_names") or [])
        room_names = list(row.get("candidate_room_names") or [])
        if teacher_names or room_names:
            all_teachers = list(
                db.scalars(select(Teacher).where(Teacher.school_id == job.school_id))
            )
            teacher_candidates = [item.id for item in all_teachers if item.name in teacher_names]
            room_candidates = [room_by_name[name].id for name in room_names if name in room_by_name]
            if len(teacher_candidates) != len(set(teacher_names)) or len(room_candidates) != len(
                set(room_names)
            ):
                raise DomainError(
                    "ai.resource_options_missing", "候选教师或教室未找到，请补充完整资料"
                )
            requirement_record.resource_options = {
                "teacher_ids": teacher_candidates or [requirement_record.teacher_id],
                "room_ids": room_candidates
                or ([requirement_record.room_id] if requirement_record.room_id else []),
            }
        requirement_by_ref[(str(row["class_name"]), str(row["subject_name"]))] = requirement_record
    db.flush()

    for row in plan_data.get("rules", []):
        requirement_ids = []
        for ref in row.get("course_refs", []):
            requirement = requirement_by_ref.get(
                (str(ref.get("class_name") or ""), str(ref.get("subject_name") or ""))
            )
            if requirement is None:
                raise DomainError(
                    "ai.rule_reference_unresolved",
                    "排课规则引用的课程不存在",
                    status=409,
                )
            requirement_ids.append(requirement.id)
        parameters = dict(row.get("parameters") or {})
        if row.get("rule_type") in {"simultaneous", "not_simultaneous"}:
            parameters["requirement_ids"] = requirement_ids
        if row.get("rule_type") == "precedence" and len(requirement_ids) == 2:
            parameters["before_requirement_id"], parameters["after_requirement_id"] = (
                requirement_ids
            )
        # A course has one consecutive composition. Updating its declared
        # composition must not leave an older incompatible hard rule active.
        existing_patterns = [
            record
            for record in db.scalars(
                select(RuleRecord).where(
                    RuleRecord.school_id == job.school_id,
                    RuleRecord.term_id == job.term_id,
                    RuleRecord.rule_type == "consecutive",
                    RuleRecord.enabled.is_(True),
                )
            )
            if row.get("rule_type") == "consecutive"
            and set(record.scope.get("requirement_ids", [])) == set(requirement_ids)
        ]
        if existing_patterns:
            for record in existing_patterns:
                record.parameters = parameters
                record.schema_version = 2 if "block_length" in parameters else 1
                record.hardness = str(row.get("hardness") or "hard")
                record.updated_by = actor_id
                record.revision += 1
            continue
        db.add(
            RuleRecord(
                school_id=job.school_id,
                term_id=job.term_id,
                rule_type=str(row["rule_type"]),
                schema_version=2
                if row.get("rule_type") == "consecutive" and "block_length" in parameters
                else 1,
                scope={
                    "type": "requirement_multi",
                    "requirement_ids": requirement_ids,
                },
                hardness=str(row.get("hardness") or "hard"),
                weight_level=5 if row.get("hardness") == "hard" else 3,
                parameters=parameters,
                created_by=actor_id,
                updated_by=actor_id,
            )
        )

    for activity in plan_data.get("activities", []):
        target_ids = [
            class_by_name[name].id
            for name in activity.get("class_names", [])
            if name in class_by_name
        ]
        activity_scope: dict[str, Any]
        if target_ids:
            activity_scope = {"type": "class", "target_ids": target_ids}
        elif activity.get("grade"):
            activity_scope = {"type": "grade", "grade": activity["grade"]}
        else:
            activity_scope = {"type": "all"}
        db.add(
            RuleRecord(
                school_id=job.school_id,
                term_id=job.term_id,
                rule_type="fixed_activity",
                schema_version=1,
                scope=activity_scope,
                hardness="hard",
                weight_level=5,
                parameters={
                    "name": activity["name"],
                    "slots": list(activity.get("slots") or []),
                    "display_mode": activity.get("display_mode") or "visible",
                    "teacher_names": list(activity.get("teacher_names") or []),
                    "room_names": list(activity.get("room_names") or []),
                },
                created_by=actor_id,
                updated_by=actor_id,
            )
        )
    db.flush()
    if plan_data.get("students"):
        from backend.services.tabular_intake import commit_students

        commit_students(db, job.school_id, job.term_id, plan_data["students"])
    if plan_data.get("grouping_draft"):
        from backend.infrastructure.models import Student
        from backend.services.grouping import commit_grouping

        students_by_no = {
            s.student_no: s.id
            for s in db.scalars(select(Student).where(Student.school_id == job.school_id))
        }
        teacher_ids = {
            t.employee_no: t.id
            for t in db.scalars(select(Teacher).where(Teacher.school_id == job.school_id))
        }
        room_ids = {
            r.name: r.id for r in db.scalars(select(Room).where(Room.school_id == job.school_id))
        }
        subject_ids = {
            s.code: s.id
            for s in db.scalars(select(Subject).where(Subject.school_id == job.school_id))
        }
        for group in plan_data["grouping_draft"]["groups"]:
            if group.get("teacher_numbers"):
                group["candidate_teacher_ids"] = [teacher_ids[n] for n in group["teacher_numbers"]]
            if group.get("room_names"):
                group["candidate_room_ids"] = [room_ids[n] for n in group["room_names"]]
            group["subject_id"] = subject_ids[group["subject_code"]]
            if group.get("student_numbers"):
                group["student_ids"] = [students_by_no[n] for n in group["student_numbers"]]
        commit_grouping(db, job.school_id, job.term_id, plan_data["grouping_draft"])
    readiness = calculate_readiness(db, job.school_id, job.term_id)
    if not readiness["can_schedule"]:
        raise DomainError(
            "schedule.precheck_failed",
            "确认内容仍未通过排课前检查",
            status=409,
            related_entities=readiness["issues"],
        )
    schedule_scope = intake_schedule_scope(plan_data, scope)
    term = db.scalar(select(Term).where(Term.id == job.term_id, Term.school_id == job.school_id))
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    effective_from, effective_to = intake_schedule_dates(schedule_scope, term)
    if base_version_id and (base_revision is None or preservation_mode is None):
        raise DomainError(
            "ai.preservation_required", "请明确基础课表修订和人工安排保留范围", status=409
        )
    schedule_plan = SchedulePlan(
        school_id=job.school_id,
        term_id=job.term_id,
        name="AI 会话生成方案",
        scope=schedule_scope,
        profile=profile,
        preserve_locked=True,
        base_version_id=base_version_id,
        base_revision=base_revision,
        preservation_mode=preservation_mode,
        effective_from=effective_from,
        effective_to=effective_to,
        created_by=actor_id,
    )
    db.add(schedule_plan)
    db.flush()
    snapshot = create_snapshot(db, schedule_plan)
    schedule_job = ScheduleJob(
        school_id=job.school_id,
        plan_id=schedule_plan.id,
        snapshot_id=snapshot.id,
        created_by=actor_id,
    )
    db.add(schedule_job)
    db.flush()
    add_job_event(db, schedule_job, "job.created", {"stage": schedule_job.stage, "progress": 0})
    outbox = enqueue_outbox(
        db,
        school_id=job.school_id,
        topic="schedule.run",
        aggregate_id=schedule_job.id,
        payload={"job_id": schedule_job.id, "source": "ai_intake"},
    )
    job.status = "scheduling"
    job.stage = "数据已导入，正在生成草稿课表"
    job.progress = 95
    job.schedule_plan_id = schedule_plan.id
    job.schedule_job_id = schedule_job.id
    job.confirmed_at = datetime.now(UTC)
    job.revision += 1
    return schedule_job, outbox
