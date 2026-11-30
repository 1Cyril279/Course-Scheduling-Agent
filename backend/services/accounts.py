from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from backend.api.security import AuthContext, granted_permissions, has_permission
from backend.infrastructure.models import AccountRole, AdminClass, Teacher, User, UserSession
from backend.services.access_policy import ROLE_LEVELS, ROLE_PERMISSIONS
from backend.shared.errors import DomainError


def lock_accounts(db: Session, context: AuthContext) -> None:
    # A school row serializes role assignment, role deletion and the last-admin
    # check on PostgreSQL; the UPDATE also takes SQLite's writer lock.
    db.execute(text("UPDATE schools SET id = id WHERE id = :id"), {"id": context.school_id})
    db.refresh(context.user)
    db.refresh(context.session)
    if not context.user.active or context.session.revoked_at is not None:
        raise DomainError("auth.expired", "登录状态已失效", status=401)
    if context.user.assigned_role is not None:
        db.refresh(context.user.assigned_role)


def assert_revision(entity: User | AccountRole, revision: int) -> None:
    if entity.revision != revision:
        raise DomainError(
            "entity.revision_conflict", "数据已被其他操作修改，请刷新后重试", status=409
        )


def role_permissions(role: AccountRole) -> set[str]:
    template = ROLE_PERMISSIONS.get(role.base_role, set())
    return set(template) if role.built_in else set(template).intersection(role.permissions)


def delegable_permissions(context: AuthContext) -> set[str]:
    permissions = granted_permissions(context)
    # School-wide schedule visibility encompasses a teacher's own timetable.
    if "schedule.view.all" in permissions:
        permissions.update({"schedule.view.own", "schedule.view.published"})
    if "report.export" in permissions:
        permissions.add("report.export.own")
    return permissions


def can_manage(context: AuthContext, base_role: str, permissions: set[str]) -> bool:
    if context.user.role == "system_admin":
        return True
    return (
        context.user.role == "academic_admin"
        and ROLE_LEVELS.get(base_role, 0) > ROLE_LEVELS["academic_admin"]
        and permissions <= delegable_permissions(context)
    )


def user_permissions(user: User) -> set[str]:
    if user.assigned_role:
        if (
            user.assigned_role.school_id != user.school_id
            or user.assigned_role.base_role != user.role
        ):
            return set()
        return role_permissions(user.assigned_role)
    return set() if user.role_id else set(ROLE_PERMISSIONS.get(user.role, set()))


def assert_manager(context: AuthContext, base_role: str, permissions: set[str]) -> None:
    if not can_manage(context, base_role, permissions):
        raise DomainError(
            "account.level_forbidden", "不能管理同级、上级或权限超过自身的账号及角色", status=403
        )


def get_role(db: Session, context: AuthContext, role_id: str) -> AccountRole:
    role = db.scalar(
        select(AccountRole).where(
            AccountRole.id == role_id, AccountRole.school_id == context.school_id
        )
    )
    if role is None:
        raise DomainError("role.not_found", "角色不存在", status=404)
    return role


def get_user(db: Session, context: AuthContext, user_id: str) -> User:
    user = db.scalar(select(User).where(User.id == user_id, User.school_id == context.school_id))
    if user is None:
        raise DomainError("user.not_found", "账号不存在", status=404)
    return user


def revoke_sessions(db: Session, user_ids: list[str], school_id: str) -> None:
    if user_ids:
        db.execute(
            update(UserSession)
            .where(
                UserSession.school_id == school_id,
                UserSession.user_id.in_(user_ids),
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        )


def validate_scope(
    db: Session,
    school_id: str,
    base_role: str,
    grades: list[str],
    teacher_id: str | None,
) -> tuple[list[str], str | None]:
    grades = sorted({grade.strip() for grade in grades if grade.strip()})
    if base_role == "grade_scheduler":
        known = known_grades(db, school_id)
        if not grades or not set(grades) <= known:
            raise DomainError(
                "account.grade_invalid", "年级排课员必须选择有效的非空年级范围", status=422
            )
        return grades, None
    if base_role == "teacher":
        if (
            teacher_id
            and db.scalar(
                select(Teacher.id).where(Teacher.id == teacher_id, Teacher.school_id == school_id)
            )
            is None
        ):
            raise DomainError("teacher.not_found", "教师档案不存在或不属于本校", status=404)
        return [], teacher_id
    return [], None


def known_grades(db: Session, school_id: str) -> set[str]:
    grades = set(db.scalars(select(AdminClass.grade).where(AdminClass.school_id == school_id)))
    for teacher in db.scalars(select(Teacher).where(Teacher.school_id == school_id)):
        grades.update(teacher.grade_ids)
    return {grade for grade in grades if grade and grade != "*"}


def account_snapshot(user: User) -> dict[str, Any]:
    return {
        "username": user.username,
        "display_name": user.display_name,
        "base_role": user.role,
        "role_id": user.role_id,
        "permissions": sorted(user_permissions(user)),
        "grade_scope": user.grade_scope,
        "teacher_id": user.teacher_id,
        "active": user.active,
        "must_change_password": user.must_change_password,
    }


def assert_last_admin(db: Session, user: User, new_role: str, active: bool) -> None:
    if user.role == "system_admin" and user.active and (new_role != "system_admin" or not active):
        another = db.scalar(
            select(User.id)
            .where(
                User.school_id == user.school_id,
                User.role == "system_admin",
                User.active.is_(True),
                User.id != user.id,
            )
            .limit(1)
        )
        if not another:
            raise DomainError("account.last_admin", "必须保留至少一个有效系统管理员", status=409)


def ensure_management_permission(context: AuthContext, permission: str) -> None:
    # Re-evaluate after obtaining the mutation lock, including a concurrent
    # downgrade or removal of the acting administrator's permissions.
    if not has_permission(context, permission):
        raise DomainError("auth.forbidden", "没有执行此操作的权限", status=403)
