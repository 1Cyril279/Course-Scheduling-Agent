from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    Request,
)
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.route_access import trace_id
from backend.api.schemas import (
    AdminClassCreate,
    AdminClassView,
    CoursePrioritySchemeUpdate,
    CoursePrioritySchemeView,
    CourseRequirementCreate,
    CourseRequirementView,
    DashboardResponse,
    EntityPatch,
    MembershipReplace,
    PeriodView,
    ReadinessResponse,
    RoomCreate,
    RoomView,
    ScheduleConfigCreate,
    ScheduleConfigPatch,
    ScheduleConfigPublish,
    ScheduleConfigView,
    StudentCreate,
    StudentView,
    SubjectCreate,
    SubjectView,
    TeacherCreate,
    TeacherView,
    TeachingClassCreate,
    TeachingClassView,
    TermCreate,
    TermView,
    WalkingGroupCreate,
    WalkingGroupView,
)
from backend.api.security import (
    AuthContext,
    ensure_grade_access,
    ensure_permission,
    get_auth_context,
    has_permission,
    require_any_permission,
    require_permission,
)
from backend.api.version_routes import list_schedule_versions
from backend.infrastructure.database import get_db
from backend.infrastructure.models import (
    AdminClass,
    CoursePriorityScheme,
    CourseRequirement,
    Period,
    Room,
    ScheduleConfig,
    ScheduleJob,
    SchedulePlan,
    ScheduleVersion,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
    Term,
    WalkingGroup,
)
from backend.services.audit import audit
from backend.services.precheck import calculate_readiness
from backend.services.schedule_config import (
    default_definition,
    ensure_priority_scheme,
    next_config_version,
    publish_config,
    published_config,
    validate_definition,
)
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


@router.post("/terms", response_model=TermView)
def create_term(
    payload: TermCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> Term:
    if context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能创建学期", status=403)
    if payload.ends_on < payload.starts_on:
        raise DomainError("term.invalid_dates", "学期结束日期不能早于开始日期")
    if payload.active:
        for item in db.scalars(
            select(Term).where(Term.school_id == context.school_id, Term.active.is_(True))
        ):
            item.active = False
    term = Term(school_id=context.school_id, **payload.model_dump())
    db.add(term)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="term.create",
        entity_type="term",
        entity_id=term.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    return term


@router.get("/terms/{term_id}/readiness", response_model=ReadinessResponse)
def term_readiness(
    term_id: str,
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能访问排课准备度", status=403)
    result = calculate_readiness(
        db,
        context.school_id,
        term_id,
        grade_scope=(
            set(context.user.grade_scope) if context.user.role == "grade_scheduler" else None
        ),
    )

    if not has_permission(context, "student.pii.view"):
        result = {**result, "issues": []}
    return result


@router.get("/terms/{term_id}/periods", response_model=list[PeriodView])
def term_periods(
    term_id: str,
    context: AuthContext = Depends(
        require_any_permission(
            "data.view", "schedule.view.all", "schedule.view.own", "schedule.view.published"
        )
    ),
    db: Session = Depends(get_db),
) -> list[Any]:
    config = published_config(db, context.school_id, term_id)
    profile_key = None
    if config is not None:
        assignment = next(
            (
                item
                for item in config.definition.get("assignments", [])
                if item.get("enabled", True)
            ),
            None,
        )
        profile_key = str(assignment["profile_key"]) if assignment else None
    return list(
        db.scalars(
            select(Period)
            .where(
                Period.school_id == context.school_id,
                Period.term_id == term_id,
                *(
                    (
                        Period.schedule_config_id == config.id,
                        Period.profile_key == profile_key,
                    )
                    if config is not None and profile_key is not None
                    else ()
                ),
            )
            .order_by(Period.sequence)
        )
    )


@router.get(
    "/terms/{term_id}/schedule-configs",
    response_model=list[ScheduleConfigView],
)
def list_schedule_configs(
    term_id: str,
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> list[ScheduleConfig]:
    return list(
        db.scalars(
            select(ScheduleConfig)
            .where(
                ScheduleConfig.school_id == context.school_id,
                ScheduleConfig.term_id == term_id,
            )
            .order_by(ScheduleConfig.version.desc())
        )
    )


@router.post(
    "/terms/{term_id}/schedule-configs",
    response_model=ScheduleConfigView,
)
def create_schedule_config(
    term_id: str,
    payload: ScheduleConfigCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> ScheduleConfig:
    if context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能修改全校作息", status=403)
    term = db.scalar(select(Term).where(Term.id == term_id, Term.school_id == context.school_id))
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    current = published_config(db, context.school_id, term_id)
    definition = payload.definition or (
        current.definition if current is not None else default_definition()
    )
    validate_definition(definition)
    config = ScheduleConfig(
        school_id=context.school_id,
        term_id=term_id,
        name=payload.name,
        version=next_config_version(db, term_id),
        state="draft",
        definition=definition,
        created_by=context.user.id,
    )
    db.add(config)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule_config.create",
        entity_type="schedule_config",
        entity_id=config.id,
        trace_id=trace_id(request),
        after={"name": config.name, "version": config.version},
    )
    db.commit()
    return config


@router.get("/schedule-configs/{config_id}", response_model=ScheduleConfigView)
def get_schedule_config(
    config_id: str,
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> ScheduleConfig:
    config = db.scalar(
        select(ScheduleConfig).where(
            ScheduleConfig.id == config_id,
            ScheduleConfig.school_id == context.school_id,
        )
    )
    if config is None:
        raise DomainError("schedule_config.not_found", "作息配置不存在", status=404)
    return config


@router.get(
    "/schedule-configs/{config_id}/periods",
    response_model=list[PeriodView],
)
def schedule_config_periods(
    config_id: str,
    context: AuthContext = Depends(
        require_any_permission(
            "data.view", "schedule.view.all", "schedule.view.own", "schedule.view.published"
        )
    ),
    db: Session = Depends(get_db),
) -> list[Period]:
    config = db.scalar(
        select(ScheduleConfig).where(
            ScheduleConfig.id == config_id,
            ScheduleConfig.school_id == context.school_id,
        )
    )
    if config is None:
        raise DomainError("schedule_config.not_found", "作息配置不存在", status=404)
    return list(
        db.scalars(
            select(Period)
            .where(
                Period.school_id == context.school_id,
                Period.schedule_config_id == config.id,
            )
            .order_by(Period.profile_key, Period.sequence)
        )
    )


@router.patch("/schedule-configs/{config_id}", response_model=ScheduleConfigView)
def patch_schedule_config(
    config_id: str,
    payload: ScheduleConfigPatch,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> ScheduleConfig:
    if context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能修改全校作息", status=403)
    config = db.scalar(
        select(ScheduleConfig)
        .where(
            ScheduleConfig.id == config_id,
            ScheduleConfig.school_id == context.school_id,
        )
        .with_for_update()
    )
    if config is None:
        raise DomainError("schedule_config.not_found", "作息配置不存在", status=404)
    if config.state != "draft":
        raise DomainError("schedule_config.not_draft", "已发布作息不能直接修改", status=409)
    if config.revision != payload.expected_revision:
        raise DomainError("schedule_config.revision_conflict", "作息已被其他用户修改", status=409)
    if payload.definition is not None:
        validate_definition(payload.definition)
        config.definition = payload.definition
    if payload.name is not None:
        config.name = payload.name
    config.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule_config.update",
        entity_type="schedule_config",
        entity_id=config.id,
        trace_id=trace_id(request),
        after={"name": config.name, "revision": config.revision},
    )
    db.commit()
    return config


@router.post(
    "/schedule-configs/{config_id}/publish",
    response_model=ScheduleConfigView,
)
def publish_schedule_config(
    config_id: str,
    payload: ScheduleConfigPublish,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> ScheduleConfig:
    if context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能发布全校作息", status=403)
    config = db.scalar(
        select(ScheduleConfig)
        .where(
            ScheduleConfig.id == config_id,
            ScheduleConfig.school_id == context.school_id,
        )
        .with_for_update()
    )
    if config is None:
        raise DomainError("schedule_config.not_found", "作息配置不存在", status=404)
    if config.revision != payload.expected_revision:
        raise DomainError("schedule_config.revision_conflict", "作息已被其他用户修改", status=409)
    publish_config(db, config, context.user.id)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="schedule_config.publish",
        entity_type="schedule_config",
        entity_id=config.id,
        trace_id=trace_id(request),
        after={"version": config.version},
    )
    db.commit()
    return config


@router.get("/course-priority-scheme", response_model=CoursePrioritySchemeView)
def get_course_priority_scheme(
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> CoursePriorityScheme:
    scheme = ensure_priority_scheme(db, context.school_id)
    db.commit()
    return scheme


@router.put("/course-priority-scheme", response_model=CoursePrioritySchemeView)
def update_course_priority_scheme(
    payload: CoursePrioritySchemeUpdate,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> CoursePriorityScheme:
    if context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能修改全校课程分级", status=403)
    scheme = ensure_priority_scheme(db, context.school_id)
    if scheme.revision != payload.expected_revision:
        raise DomainError("priority.revision_conflict", "课程分级已被其他用户修改", status=409)
    codes = [str(item.get("code", "")).strip() for item in payload.tiers]
    if (
        not 2 <= len(codes) <= 12
        or any(not code for code in codes)
        or len(set(codes)) != len(codes)
    ):
        raise DomainError("priority.invalid_tiers", "课程重要性需要2到12个不重复等级")
    used_codes = set(
        db.scalars(select(Subject.importance_tier).where(Subject.school_id == context.school_id))
    )
    used_codes.update(
        code
        for code in db.scalars(
            select(CourseRequirement.importance_tier).where(
                CourseRequirement.school_id == context.school_id,
                CourseRequirement.importance_tier.is_not(None),
            )
        )
        if code
    )
    missing_used_codes = used_codes - set(codes)
    if missing_used_codes:
        raise DomainError(
            "priority.tier_in_use",
            f"请先调整仍在使用的课程等级：{'、'.join(sorted(missing_used_codes))}",
            status=409,
        )
    for index, tier in enumerate(payload.tiers, 1):
        weight = tier.get("weight")
        if not isinstance(weight, int) or isinstance(weight, bool) or not 1 <= weight <= 100:
            raise DomainError("priority.invalid_weight", "重要性权重必须在1到100之间")
        tier["rank"] = index
    scheme.tiers = payload.tiers
    scheme.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="course_priority_scheme.update",
        entity_type="course_priority_scheme",
        entity_id=scheme.id,
        trace_id=trace_id(request),
        after={"tiers": payload.tiers},
    )
    db.commit()
    return scheme


@router.get("/dashboard", response_model=DashboardResponse)
def dashboard(
    term_id: str | None = None,
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    term = (
        db.scalar(select(Term).where(Term.id == term_id, Term.school_id == context.school_id))
        if term_id
        else db.scalar(
            select(Term).where(Term.school_id == context.school_id, Term.active.is_(True))
        )
    )
    readiness = (
        calculate_readiness(
            db,
            context.school_id,
            term.id,
            grade_scope=(
                set(context.user.grade_scope) if context.user.role == "grade_scheduler" else None
            ),
        )
        if term
        else {
            "score": 0,
            "can_schedule": False,
            "metrics": [],
            "issues": [],
        }
    )
    # Follow the version list policy even when a newer private draft exists.
    version = None
    if term and any(
        has_permission(context, p)
        for p in ("schedule.view.all", "schedule.view.own", "schedule.view.published")
    ):
        visible_versions = list_schedule_versions(term.id, context, db)
        if visible_versions:
            version = db.get(ScheduleVersion, visible_versions[0]["id"])
    jobs = list(
        db.scalars(
            select(ScheduleJob)
            .join(SchedulePlan, SchedulePlan.id == ScheduleJob.plan_id)
            .where(
                ScheduleJob.school_id == context.school_id,
                SchedulePlan.term_id == (term.id if term else ""),
            )
            .order_by(ScheduleJob.created_at.desc())
            .limit(5)
        )
    )
    if context.user.role == "teacher":
        readiness = {
            "score": 0,
            "can_schedule": False,
            "metrics": [],
            "issues": [],
        }
        jobs = []
    elif context.user.role == "grade_scheduler":
        jobs = [job for job in jobs if job.created_by == context.user.id]
    if not has_permission(context, "data.view"):
        readiness = {"score": 0, "can_schedule": False, "metrics": [], "issues": []}
    elif not has_permission(context, "student.pii.view"):
        readiness = {**readiness, "issues": []}
    if not has_permission(context, "schedule.run"):
        jobs = []
    if not any(
        has_permission(context, p)
        for p in ("schedule.view.all", "schedule.view.own", "schedule.view.published")
    ):
        version = None
    return {
        "school": context.school.name,
        "term": term,
        "current_version": (
            {
                "id": version.id,
                "name": version.name,
                "state": version.state,
                "revision": version.revision,
                "quality_score": version.quality_score,
            }
            if version
            else None
        ),
        "readiness": readiness,
        "recent_jobs": [
            {
                "id": job.id,
                "stage": job.stage,
                "status": job.status,
                "score": job.score,
                "created_at": job.created_at.isoformat(),
            }
            for job in jobs
        ],
    }


ENTITY_CONFIG: dict[str, tuple[type[Any], type[BaseModel], set[str]]] = {
    "teachers": (
        Teacher,
        TeacherView,
        {
            "employee_no",
            "name",
            "subject_code",
            "weekly_capacity",
            "grade_ids",
            "unavailable_slots",
            "preferred_slots",
            "declared_weekly_periods",
            "max_daily_periods",
            "max_consecutive_periods",
            "allow_double_period",
            "active",
        },
    ),
    "admin-classes": (
        AdminClass,
        AdminClassView,
        {
            "term_id",
            "name",
            "grade",
            "class_type",
            "head_teacher_id",
            "fixed_room_id",
            "student_count",
        },
    ),
    "students": (
        Student,
        StudentView,
        {"student_no", "name", "admin_class_id", "selection", "special_tags"},
    ),
    "rooms": (
        Room,
        RoomView,
        {"name", "room_type", "capacity", "unavailable_slots", "allows_walking"},
    ),
    "subjects": (
        Subject,
        SubjectView,
        {"code", "name", "room_type", "importance_tier", "time_preferences"},
    ),
    "teaching-classes": (
        TeachingClass,
        TeachingClassView,
        {
            "term_id",
            "name",
            "grade",
            "subject_id",
            "teacher_id",
            "room_id",
            "max_size",
            "weekly_lessons",
            "walking_group_id",
        },
    ),
    "course-requirements": (
        CourseRequirement,
        CourseRequirementView,
        {
            "term_id",
            "subject_id",
            "target_type",
            "target_id",
            "teacher_id",
            "room_id",
            "weekly_lessons",
            "duration",
            "walking_group_id",
            "locked_slots",
            "importance_tier",
            "time_preferences",
        },
    ),
}


CREATE_SCHEMA: dict[str, type[BaseModel]] = {
    "teachers": TeacherCreate,
    "admin-classes": AdminClassCreate,
    "students": StudentCreate,
    "rooms": RoomCreate,
    "subjects": SubjectCreate,
    "teaching-classes": TeachingClassCreate,
    "course-requirements": CourseRequirementCreate,
}


def _list_entities(
    entity: str, context: AuthContext, db: Session, term_id: str | None
) -> list[Any]:
    ensure_permission(context, "data.view")
    if entity == "students":
        ensure_permission(context, "student.pii.view")
    model, _, _ = ENTITY_CONFIG[entity]
    query = select(model).where(model.school_id == context.school_id)
    if term_id and entity == "students":
        query = query.join(AdminClass, AdminClass.id == Student.admin_class_id).where(
            AdminClass.school_id == context.school_id,
            AdminClass.term_id == term_id,
        )
    elif term_id and hasattr(model, "term_id"):
        query = query.where(model.term_id == term_id)
    rows = list(db.scalars(query.order_by(model.created_at.desc())))
    if context.user.role == "grade_scheduler":
        allowed = set(context.user.grade_scope)
        rows = [
            item
            for item in rows
            if "*" in _entity_grades(entity, item, db)
            or _entity_grades(entity, item, db).intersection(allowed)
        ]
    if not has_permission(context, "student.pii.view"):
        view_schema = ENTITY_CONFIG[entity][1]
        return [
            {**view_schema.model_validate(item).model_dump(), "source_profile": {}} for item in rows
        ]
    return rows


def _entity_grades(entity: str, item: Any, db: Session) -> set[str]:
    if entity == "teachers":
        return set(item.grade_ids)
    if entity in {"admin-classes", "teaching-classes"}:
        return {item.grade}
    if entity == "students":
        admin_class = db.get(AdminClass, item.admin_class_id)
        return {admin_class.grade} if admin_class else set()
    if entity == "course-requirements":
        if item.target_type == "admin_class":
            admin_target = db.get(AdminClass, item.target_id)
            return {admin_target.grade} if admin_target else set()
        teaching_target = db.get(TeachingClass, item.target_id)
        return {teaching_target.grade} if teaching_target else set()
    # Rooms and subjects are shared resources and remain visible to scoped schedulers.
    return {"*"}


def _require_scoped_object(
    db: Session,
    model: type[Any],
    object_id: str | None,
    context: AuthContext,
    *,
    title: str,
    term_id: str | None = None,
) -> Any | None:
    if not object_id:
        return None
    query = select(model).where(
        model.id == object_id,
        model.school_id == context.school_id,
    )
    if term_id is not None and hasattr(model, "term_id"):
        query = query.where(model.term_id == term_id)
    item = db.scalar(query)
    if item is None:
        raise DomainError(
            "entity.reference_invalid",
            f"{title}不存在、属于其他学校或不属于当前学期",
            status=409,
        )
    return item


def _validate_entity_references(
    entity: str,
    values: dict[str, Any],
    context: AuthContext,
    db: Session,
    *,
    current: Any | None = None,
) -> None:
    term_id = values.get("term_id") or getattr(current, "term_id", None)
    if term_id:
        _require_scoped_object(db, Term, term_id, context, title="学期")
    if entity in {"subjects", "course-requirements"}:
        scheme = ensure_priority_scheme(db, context.school_id)
        tier = values.get("importance_tier", getattr(current, "importance_tier", None))
        if tier is not None and tier not in {str(item["code"]) for item in scheme.tiers}:
            raise DomainError("priority.unknown_tier", "课程重要性等级不存在", status=409)
        preferences = values.get("time_preferences", getattr(current, "time_preferences", {}))
        if not isinstance(preferences, dict):
            raise DomainError("priority.invalid_preferences", "课程时段策略格式不正确")
        valid_policies = {"preferred", "neutral", "avoid", "forbidden"}
        for band_id, preference in preferences.items():
            policy = preference.get("policy") if isinstance(preference, dict) else preference
            if policy not in valid_policies:
                raise DomainError("priority.invalid_policy", f"{band_id}的课程时段策略不正确")
            if isinstance(preference, dict):
                priority = preference.get("priority", 5)
                if (
                    not isinstance(priority, int)
                    or isinstance(priority, bool)
                    or not 1 <= priority <= 5
                ):
                    raise DomainError(
                        "priority.invalid_policy_weight", "时段策略优先级必须在1到5之间"
                    )
        if term_id:
            config = published_config(db, context.school_id, str(term_id))
            valid_bands = (
                {str(item["key"]) for item in config.definition.get("time_bands", [])}
                if config is not None
                else set()
            )
            invalid_bands = set(preferences) - valid_bands
            if invalid_bands:
                raise DomainError(
                    "priority.unknown_time_band",
                    f"课程策略引用了无效时间组：{', '.join(sorted(invalid_bands))}",
                )
    if entity == "teachers":
        for grade in values.get("grade_ids", getattr(current, "grade_ids", [])):
            ensure_grade_access(context, grade)
        return
    if entity == "admin-classes":
        ensure_grade_access(context, values.get("grade") or getattr(current, "grade", None))
        _require_scoped_object(
            db,
            Teacher,
            values.get("head_teacher_id", getattr(current, "head_teacher_id", None)),
            context,
            title="班主任",
        )
        _require_scoped_object(
            db,
            Room,
            values.get("fixed_room_id", getattr(current, "fixed_room_id", None)),
            context,
            title="固定教室",
        )
    elif entity == "students":
        admin_class = _require_scoped_object(
            db,
            AdminClass,
            values.get("admin_class_id") or getattr(current, "admin_class_id", None),
            context,
            title="行政班",
        )
        ensure_grade_access(context, getattr(admin_class, "grade", None))
    elif entity == "teaching-classes":
        grade = values.get("grade") or getattr(current, "grade", None)
        ensure_grade_access(context, grade)
        _require_scoped_object(
            db,
            Subject,
            values.get("subject_id", getattr(current, "subject_id", None)),
            context,
            title="科目",
        )
        _require_scoped_object(
            db,
            Teacher,
            values.get("teacher_id", getattr(current, "teacher_id", None)),
            context,
            title="教师",
        )
        _require_scoped_object(
            db,
            Room,
            values.get("room_id", getattr(current, "room_id", None)),
            context,
            title="教室",
        )
        walking_group = _require_scoped_object(
            db,
            WalkingGroup,
            values.get(
                "walking_group_id",
                getattr(current, "walking_group_id", None),
            ),
            context,
            title="走班组",
            term_id=term_id,
        )
        if walking_group is not None and walking_group.grade != grade:
            raise DomainError(
                "entity.reference_invalid",
                "教学班与走班组必须属于同一年级",
                status=409,
            )
    elif entity == "course-requirements":
        _require_scoped_object(
            db,
            Subject,
            values.get("subject_id", getattr(current, "subject_id", None)),
            context,
            title="科目",
        )
        _require_scoped_object(
            db,
            Teacher,
            values.get("teacher_id", getattr(current, "teacher_id", None)),
            context,
            title="教师",
        )
        _require_scoped_object(
            db,
            Room,
            values.get("room_id", getattr(current, "room_id", None)),
            context,
            title="教室",
        )
        target_type = values.get("target_type") or getattr(current, "target_type", None)
        if target_type not in {"admin_class", "teaching_class"}:
            raise DomainError(
                "entity.reference_type_invalid",
                "课程目标类型无效",
                status=409,
            )
        target_id = values.get("target_id") or getattr(current, "target_id", None)
        target_model = AdminClass if target_type == "admin_class" else TeachingClass
        target = _require_scoped_object(
            db, target_model, target_id, context, title="课程目标", term_id=term_id
        )
        ensure_grade_access(context, getattr(target, "grade", None))
        walking_group = _require_scoped_object(
            db,
            WalkingGroup,
            values.get(
                "walking_group_id",
                getattr(current, "walking_group_id", None),
            ),
            context,
            title="走班组",
            term_id=term_id,
        )
        if walking_group is not None and target is not None and walking_group.grade != target.grade:
            raise DomainError(
                "entity.reference_invalid",
                "课程目标与走班组必须属于同一年级",
                status=409,
            )


def _create_entity(
    entity: str,
    payload: Any,
    request: Request,
    context: AuthContext,
    db: Session,
) -> Any:
    if entity == "subjects" and context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能新增全校课程", status=403)
    model, _, _ = ENTITY_CONFIG[entity]
    values = payload.model_dump()
    _validate_entity_references(entity, values, context, db)
    item = model(school_id=context.school_id, **values)
    db.add(item)
    db.flush()
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action=f"{entity}.create",
        entity_type=entity,
        entity_id=item.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    return item


def _patch_entity(
    entity: str,
    entity_id: str,
    payload: EntityPatch,
    request: Request,
    context: AuthContext,
    db: Session,
) -> Any:
    if entity == "subjects" and context.user.role == "grade_scheduler":
        raise DomainError("auth.forbidden", "年级排课员不能修改全校课程", status=403)
    model, _, allowed = ENTITY_CONFIG[entity]
    item = db.scalar(
        select(model)
        .where(model.id == entity_id, model.school_id == context.school_id)
        .with_for_update()
    )
    if item is None:
        raise DomainError("entity.not_found", "记录不存在", status=404)
    if item.revision != payload.expected_revision:
        raise DomainError("entity.revision_conflict", "记录已被其他用户修改", status=409)
    unknown = set(payload.changes) - allowed
    if unknown:
        raise DomainError(
            "entity.unknown_fields",
            "包含不可修改字段",
            field_errors={"changes": sorted(unknown)},
        )
    if entity == "teachers":
        current_values = {field: getattr(item, field) for field in TeacherCreate.model_fields}
        try:
            validated = TeacherCreate.model_validate({**current_values, **payload.changes})
        except ValidationError as exc:
            raise DomainError(
                "entity.invalid_teacher",
                "教师信息格式不正确",
                status=422,
                detail="；".join(
                    f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}"
                    for issue in exc.errors()
                ),
            ) from exc
        payload.changes = {field: getattr(validated, field) for field in payload.changes}
    _validate_entity_references(entity, payload.changes, context, db, current=item)
    before = {key: getattr(item, key) for key in payload.changes}
    for key, value in payload.changes.items():
        setattr(item, key, value)
    item.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action=f"{entity}.update",
        entity_type=entity,
        entity_id=item.id,
        trace_id=trace_id(request),
        before=before,
        after=payload.changes,
    )
    db.commit()
    return item


def _delete_entity(
    entity: str,
    entity_id: str,
    request: Request,
    context: AuthContext,
    db: Session,
) -> None:
    """Delete one base-data record.

    Referential integrity is enforced by the database: a record still referenced
    by courses, memberships or classes is refused and reported, never cascaded.
    Deletion is reserved for administrators rather than grade-scoped schedulers.
    """
    if context.user.role == "grade_scheduler":
        raise DomainError(
            "auth.grade_forbidden",
            "年级排课员不能删除基础数据",
            status=403,
            detail="删除会影响其他年级共享的数据，请联系教务管理员。",
        )
    model, _, _ = ENTITY_CONFIG[entity]
    item = db.scalar(
        select(model)
        .where(model.id == entity_id, model.school_id == context.school_id)
        .with_for_update()
    )
    if item is None:
        raise DomainError("entity.not_found", "数据不存在", status=404)
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action=f"{entity}.delete",
        entity_type=entity,
        entity_id=entity_id,
        trace_id=trace_id(request),
        before=_entity_snapshot(item),
        after=None,
    )
    db.delete(item)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise DomainError(
            "entity.in_use",
            "该数据仍被其他记录引用，无法删除",
            status=409,
            detail="请先删除引用它的课程需求、成员关系或关联班级。",
        ) from exc
    db.commit()


def _entity_snapshot(item: Any) -> dict[str, Any]:
    """JSON-safe column snapshot for the audit log."""
    snapshot: dict[str, Any] = {}
    for column in item.__table__.columns:
        if column.name == "school_id":
            continue
        value = getattr(item, column.name, None)
        if isinstance(value, datetime | date):
            value = value.isoformat()
        snapshot[column.name] = value
    return snapshot


def register_entity_routes(entity: str) -> None:
    _, view_schema, _ = ENTITY_CONFIG[entity]
    create_schema = CREATE_SCHEMA[entity]

    async def list_endpoint(
        term_id: str | None = None,
        context: AuthContext = Depends(get_auth_context),
        db: Session = Depends(get_db),
    ) -> list[Any]:
        return _list_entities(entity, context, db, term_id)

    async def create_endpoint(
        payload: dict[str, Any],
        request: Request,
        context: AuthContext = Depends(require_permission("data.manage")),
        db: Session = Depends(get_db),
    ) -> Any:
        validated = create_schema.model_validate(payload)
        return _create_entity(entity, validated, request, context, db)

    async def patch_endpoint(
        entity_id: str,
        payload: EntityPatch,
        request: Request,
        context: AuthContext = Depends(require_permission("data.manage")),
        db: Session = Depends(get_db),
    ) -> Any:
        return _patch_entity(entity, entity_id, payload, request, context, db)

    async def delete_endpoint(
        entity_id: str,
        request: Request,
        context: AuthContext = Depends(require_permission("data.manage")),
        db: Session = Depends(get_db),
    ) -> None:
        _delete_entity(entity, entity_id, request, context, db)

    list_endpoint.__name__ = f"list_{entity.replace('-', '_')}"
    create_endpoint.__name__ = f"create_{entity.replace('-', '_')}"
    patch_endpoint.__name__ = f"patch_{entity.replace('-', '_')}"
    delete_endpoint.__name__ = f"delete_{entity.replace('-', '_')}"
    create_endpoint.__annotations__["payload"] = create_schema
    list_response_model = list[view_schema]  # type: ignore[valid-type]
    router.add_api_route(
        f"/{entity}", list_endpoint, methods=["GET"], response_model=list_response_model
    )
    router.add_api_route(
        f"/{entity}", create_endpoint, methods=["POST"], response_model=view_schema
    )
    router.add_api_route(
        f"/{entity}/{{entity_id}}",
        patch_endpoint,
        methods=["PATCH"],
        response_model=view_schema,
    )
    router.add_api_route(
        f"/{entity}/{{entity_id}}",
        delete_endpoint,
        methods=["DELETE"],
        status_code=204,
    )


for _entity in ENTITY_CONFIG:
    register_entity_routes(_entity)


@router.put("/teaching-classes/{teaching_class_id}/members")
def replace_teaching_class_members(
    teaching_class_id: str,
    payload: MembershipReplace,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    teaching_class = db.scalar(
        select(TeachingClass)
        .where(
            TeachingClass.id == teaching_class_id,
            TeachingClass.school_id == context.school_id,
        )
        .with_for_update()
    )
    if teaching_class is None:
        raise DomainError("teaching_class.not_found", "教学班不存在", status=404)
    if teaching_class.revision != payload.expected_revision:
        raise DomainError("entity.revision_conflict", "教学班已被其他用户修改", status=409)
    ensure_grade_access(context, teaching_class.grade)
    students = set(
        db.scalars(
            select(Student.id)
            .join(AdminClass, AdminClass.id == Student.admin_class_id)
            .where(
                Student.school_id == context.school_id,
                Student.id.in_(payload.student_ids),
                AdminClass.school_id == context.school_id,
                AdminClass.term_id == teaching_class.term_id,
                AdminClass.grade == teaching_class.grade,
            )
        )
    )
    if students != set(payload.student_ids):
        raise DomainError("student.not_found", "部分学生不存在或不属于当前学校")
    existing = list(
        db.scalars(
            select(TeachingClassMembership).where(
                TeachingClassMembership.teaching_class_id == teaching_class_id
            )
        )
    )
    before = [item.student_id for item in existing]
    for item in existing:
        db.delete(item)
    for student_id in payload.student_ids:
        db.add(
            TeachingClassMembership(
                school_id=context.school_id,
                teaching_class_id=teaching_class_id,
                student_id=student_id,
            )
        )
    teaching_class.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="teaching_class.members.replace",
        entity_type="teaching_class",
        entity_id=teaching_class.id,
        trace_id=trace_id(request),
        before={"student_ids": before},
        after={"student_ids": payload.student_ids},
    )
    db.commit()
    return {"student_ids": payload.student_ids, "revision": teaching_class.revision}


@router.get("/walking-groups", response_model=list[WalkingGroupView])
def list_walking_groups(
    term_id: str,
    context: AuthContext = Depends(require_permission("data.view")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能访问走班配置", status=403)
    groups = list(
        db.scalars(
            select(WalkingGroup).where(
                WalkingGroup.school_id == context.school_id,
                WalkingGroup.term_id == term_id,
            )
        )
    )
    if context.user.role == "grade_scheduler":
        groups = [item for item in groups if item.grade in set(context.user.grade_scope)]
    return [
        {
            **WalkingGroupView.model_validate(group).model_dump(),
            "teaching_class_ids": list(
                db.scalars(
                    select(TeachingClass.id).where(TeachingClass.walking_group_id == group.id)
                )
            ),
        }
        for group in groups
    ]


@router.post("/walking-groups", response_model=WalkingGroupView)
def create_walking_group(
    payload: WalkingGroupCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ensure_grade_access(context, payload.grade)
    _require_scoped_object(db, Term, payload.term_id, context, title="学期")
    for admin_class_id in payload.admin_class_ids:
        admin_class = _require_scoped_object(
            db,
            AdminClass,
            admin_class_id,
            context,
            title="行政班",
            term_id=payload.term_id,
        )
        ensure_grade_access(context, getattr(admin_class, "grade", None))
        if getattr(admin_class, "grade", None) != payload.grade:
            raise DomainError(
                "entity.reference_invalid",
                "走班组行政班必须属于同一年级",
                status=409,
            )
    group = WalkingGroup(
        school_id=context.school_id,
        term_id=payload.term_id,
        code=payload.code,
        name=payload.name,
        grade=payload.grade,
        weekly_occurrences=payload.weekly_occurrences,
        duration=payload.duration,
        admin_class_ids=payload.admin_class_ids,
    )
    db.add(group)
    db.flush()
    classes = list(
        db.scalars(
            select(TeachingClass)
            .where(
                TeachingClass.school_id == context.school_id,
                TeachingClass.term_id == payload.term_id,
                TeachingClass.grade == payload.grade,
                TeachingClass.id.in_(payload.teaching_class_ids),
            )
            .with_for_update()
        )
    )
    if len(classes) != len(set(payload.teaching_class_ids)):
        raise DomainError("teaching_class.not_found", "部分教学班不存在")
    for item in classes:
        item.walking_group_id = group.id
        item.weekly_lessons = payload.weekly_occurrences
        item.revision += 1
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="walking_group.create",
        entity_type="walking_group",
        entity_id=group.id,
        trace_id=trace_id(request),
        after=payload.model_dump(mode="json"),
    )
    db.commit()
    return {
        **WalkingGroupView.model_validate(group).model_dump(),
        "teaching_class_ids": payload.teaching_class_ids,
    }


@router.post("/walking-groups/{group_id}/validate")
def validate_walking_group(
    group_id: str,
    context: AuthContext = Depends(require_permission("data.manage")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if context.user.role == "teacher":
        raise DomainError("auth.forbidden", "教师账号不能访问走班配置", status=403)
    group = db.scalar(
        select(WalkingGroup).where(
            WalkingGroup.id == group_id, WalkingGroup.school_id == context.school_id
        )
    )
    if group is None:
        raise DomainError("walking_group.not_found", "同步走班组不存在", status=404)
    ensure_grade_access(context, group.grade)
    readiness = calculate_readiness(db, context.school_id, group.term_id)
    issues = [
        item
        for item in readiness["issues"]
        if any(entity.get("id") == group_id for entity in item["related_entities"])
    ]
    return {"valid": not issues, "issues": issues}
