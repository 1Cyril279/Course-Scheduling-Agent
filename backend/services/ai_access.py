"""Bind AI conversation history and outbound context to the creator's authority."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from backend.infrastructure.models import AIConversionJob, User
from backend.services.accounts import user_permissions
from backend.shared.errors import DomainError


def ai_access_snapshot(user: User) -> dict[str, Any]:
    return {"role": user.role, "grades": sorted(user.grade_scope)}


def ensure_ai_job_scope(job: AIConversionJob, user: User) -> None:
    if user.role != "grade_scheduler":
        return
    scope = (job.provider_snapshot or {}).get("access_scope") or {}
    grades = scope.get("grades")
    # Old unscoped conversations can contain school-wide context. Keep them
    # available to school administrators, never infer a narrower scope.
    if (
        scope.get("role") != "grade_scheduler"
        or not isinstance(grades, list)
        or not grades
        or not set(grades).issubset(user.grade_scope)
    ):
        raise DomainError(
            "auth.grade_forbidden", "历史 AI 会话超出当前年级权限，请新建会话", status=403
        )


def ai_job_actor(db: Session, job: AIConversionJob) -> User:
    user = db.get(User, job.created_by)
    if (
        user is None
        or user.school_id != job.school_id
        or not user.active
        or user.must_change_password
    ):
        raise DomainError("auth.forbidden", "AI 任务创建者的账号已不可用", status=403)
    permissions = user_permissions(user)
    if "*" not in permissions and "ai.convert" not in permissions:
        raise DomainError("auth.forbidden", "AI 任务创建者已无资料整理权限", status=403)
    ensure_ai_job_scope(job, user)
    return user
