from __future__ import annotations

from typing import Any

from fastapi import (
    Request,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.api.security import (
    AuthContext,
    ensure_grade_access,
    ensure_permission,
    has_permission,
)
from backend.infrastructure.models import (
    AdminClass,
    ExportJob,
    ScheduleEntry,
    ScheduleJob,
    SchedulePlan,
    ScheduleVersion,
    TeachingClass,
)
from backend.services.timetable import (
    version_entries,
)
from backend.shared.errors import DomainError


def trace_id(request: Request) -> str:
    return str(request.state.trace_id)


def _ensure_plan_access(context: AuthContext, plan: SchedulePlan) -> None:
    if context.user.role != "grade_scheduler":
        return
    if plan.scope.get("type") == "local":
        grades = set(plan.scope.get("grades", []))
        if (
            plan.created_by != context.user.id
            or not grades
            or not grades.issubset(set(context.user.grade_scope))
        ):
            raise DomainError(
                "auth.grade_forbidden",
                "局部排课方案超出允许年级",
                status=403,
            )
        return
    grades = set(plan.scope.get("grades", []))
    if (
        plan.scope.get("type") != "grade"
        or not grades
        or not grades.issubset(set(context.user.grade_scope))
    ):
        raise DomainError("auth.grade_forbidden", "排课方案超出允许年级", status=403)


def _ensure_schedule_job_access(
    db: Session,
    context: AuthContext,
    job: ScheduleJob,
) -> None:
    if context.user.role != "grade_scheduler":
        return
    plan = db.get(SchedulePlan, job.plan_id)
    if plan is None:
        raise DomainError("schedule.plan_not_found", "排课方案不存在", status=404)
    _ensure_plan_access(context, plan)


def _schedule_job_visible(db: Session, context: AuthContext, job: ScheduleJob) -> bool:
    """Non-raising counterpart of _ensure_schedule_job_access, for list filtering."""
    try:
        _ensure_schedule_job_access(db, context, job)
    except DomainError:
        return False
    return True


def _visible_version_entries(
    db: Session,
    context: AuthContext,
    version_id: str,
) -> list[Any]:
    ensure_permission(context, "schedule.view.all", "schedule.view.own", "schedule.view.published")
    entries = version_entries(db, context.school_id, version_id)
    if context.user.role == "teacher":
        version = db.get(ScheduleVersion, version_id)
        if version is None or version.state != "published":
            raise DomainError("auth.forbidden", "教师只能查看已发布课表", status=403)
        if has_permission(context, "schedule.view.published"):
            return entries
        if not context.user.teacher_id:
            return []
        return [item for item in entries if item.teacher_id == context.user.teacher_id]
    if context.user.role != "grade_scheduler":
        return entries
    allowed = set(context.user.grade_scope)
    visible: list[Any] = []
    for entry in entries:
        target_model = AdminClass if entry.target_type == "admin_class" else TeachingClass
        target = db.get(target_model, entry.target_id)
        if (
            target
            and getattr(target, "school_id", None) == context.school_id
            and getattr(target, "grade", None) in allowed
        ):
            visible.append(entry)
    return visible


def _version_fully_visible(
    db: Session,
    context: AuthContext,
    version_id: str,
) -> bool:
    total = db.scalar(
        select(func.count(ScheduleEntry.id)).where(
            ScheduleEntry.school_id == context.school_id,
            ScheduleEntry.version_id == version_id,
        )
    )
    return len(_visible_version_entries(db, context, version_id)) == int(total or 0)


def _ensure_entry_access(
    db: Session,
    context: AuthContext,
    entry_id: str | None,
    *,
    version_id: str,
) -> None:
    if not entry_id:
        return
    entry = db.scalar(
        select(ScheduleEntry).where(
            ScheduleEntry.id == entry_id,
            ScheduleEntry.version_id == version_id,
            ScheduleEntry.school_id == context.school_id,
        )
    )
    if entry is None:
        raise DomainError("schedule.entry_not_found", "课程安排不存在", status=404)
    if context.user.role == "teacher":
        if not context.user.teacher_id or entry.teacher_id != context.user.teacher_id:
            raise DomainError("auth.forbidden", "不能访问其他教师的课程", status=403)
    elif context.user.role == "grade_scheduler":
        target_model = AdminClass if entry.target_type == "admin_class" else TeachingClass
        target = db.get(target_model, entry.target_id)
        ensure_grade_access(context, getattr(target, "grade", None))


def _require_version_access(
    db: Session,
    context: AuthContext,
    version_id: str,
) -> ScheduleVersion:
    ensure_permission(context, "schedule.view.all", "schedule.view.own", "schedule.view.published")
    version = db.scalar(
        select(ScheduleVersion).where(
            ScheduleVersion.id == version_id,
            ScheduleVersion.school_id == context.school_id,
        )
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    if context.user.role == "teacher" and version.state != "published":
        raise DomainError("auth.forbidden", "教师只能查看已发布课表", status=403)
    if (
        context.user.role == "grade_scheduler"
        or (
            context.user.role == "teacher"
            and not has_permission(context, "schedule.view.published")
        )
    ) and not _visible_version_entries(db, context, version_id):
        raise DomainError("auth.forbidden", "不能访问此课表版本", status=403)
    return version


def _ensure_export_access(db: Session, context: AuthContext, export: ExportJob) -> None:
    _require_version_access(db, context, export.version_id)
    if not has_permission(context, "report.export"):
        if (
            context.user.role != "teacher"
            or not context.user.teacher_id
            or export.created_by != context.user.id
            or export.scope.get("type") != "teacher"
            or export.scope.get("teacher_ids") != [context.user.teacher_id]
            or export.scope.get("own_only") is not True
        ):
            raise DomainError("export.scope_forbidden", "不能访问非本人的课表导出", status=403)
    if context.user.role == "grade_scheduler":
        exported_grades = export.scope.get("grades")
        if (
            export.created_by != context.user.id
            or export.scope.get("type") != "grade"
            or not isinstance(exported_grades, list)
            or not exported_grades
            or not set(exported_grades).issubset(context.user.grade_scope)
        ):
            raise DomainError(
                "auth.grade_forbidden",
                "历史导出超出当前年级权限，请重新生成",
                status=403,
            )
