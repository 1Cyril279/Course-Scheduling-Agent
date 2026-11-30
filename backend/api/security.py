from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Cookie, Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.database import get_db, set_tenant
from backend.infrastructure.models import School, User, UserSession
from backend.services.access_policy import ROLE_NAMES, ROLE_PERMISSIONS
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class AuthContext:
    user: User
    school: School
    session: UserSession

    @property
    def school_id(self) -> str:
        return self.school.id

    def can_access_grade(self, grade: str | None) -> bool:
        if self.user.role != "grade_scheduler":
            return True
        return grade is not None and grade in set(self.user.grade_scope)


def create_user_session(db: Session, user: User) -> tuple[UserSession, str]:
    settings = get_settings()
    raw_token = secrets.token_urlsafe(40)
    session = UserSession(
        school_id=user.school_id,
        user_id=user.id,
        token_hash=hash_token(raw_token),
        csrf_token=secrets.token_urlsafe(24),
        expires_at=datetime.now(UTC) + timedelta(hours=settings.session_hours),
    )
    db.add(session)
    db.flush()
    return session, raw_token


def get_session_context(
    scheduler_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    if not scheduler_session:
        raise DomainError("auth.required", "请先登录", status=401)
    session = db.scalar(
        select(UserSession).where(UserSession.token_hash == hash_token(scheduler_session))
    )
    now = datetime.now(UTC)
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at.replace(tzinfo=UTC) <= now
    ):
        raise DomainError("auth.expired", "登录状态已失效", status=401)
    user = db.get(User, session.user_id)
    school = db.get(School, session.school_id)
    if user is None or school is None or not user.active or user.school_id != session.school_id:
        raise DomainError("auth.invalid", "账号不可用", status=401)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        set_tenant(db, school.id)
    validate_user_role(user, school)
    db.info["school_id"] = school.id
    return AuthContext(user=user, school=school, session=session)


def get_auth_context(context: AuthContext = Depends(get_session_context)) -> AuthContext:
    if context.user.must_change_password:
        raise DomainError("auth.password_change_required", "请先修改临时密码", status=403)
    return context


def require_session_csrf(
    request: Request,
    context: AuthContext = Depends(get_session_context),
    x_csrf_token: str | None = Header(default=None),
) -> AuthContext:
    check_csrf(request, context, x_csrf_token)
    return context


def check_csrf(request: Request, context: AuthContext, token: str | None) -> None:
    if request.method not in {"GET", "HEAD", "OPTIONS"} and (
        not token or not secrets.compare_digest(token, context.session.csrf_token)
    ):
        raise DomainError("auth.csrf", "请求安全校验失败，请刷新页面后重试", status=403)


def require_csrf(
    request: Request,
    context: AuthContext = Depends(get_auth_context),
    x_csrf_token: str | None = Header(default=None),
) -> AuthContext:
    check_csrf(request, context, x_csrf_token)
    return context


def granted_permissions(context: AuthContext) -> set[str]:
    template = set(ROLE_PERMISSIONS.get(context.user.role, set()))
    role = context.user.assigned_role if context.user.role_id else None
    if role is None:
        return set() if context.user.role_id else template
    if role.school_id != context.school_id or role.base_role != context.user.role:
        return set()
    if role.built_in:
        return template
    return template.intersection(role.permissions)


def has_permission(context: AuthContext, permission: str) -> bool:
    granted = granted_permissions(context)
    return "*" in granted or permission in granted


def ensure_grade_access(context: AuthContext, grade: str | None) -> None:
    if not context.can_access_grade(grade):
        raise DomainError(
            "auth.grade_forbidden",
            "不能访问权限范围外的年级",
            status=403,
        )


def require_permission(permission: str) -> Callable[..., AuthContext]:
    def dependency(context: AuthContext = Depends(require_csrf)) -> AuthContext:
        if not has_permission(context, permission):
            raise DomainError("auth.forbidden", "没有执行此操作的权限", status=403)
        return context

    return dependency


def ensure_permission(context: AuthContext, *permissions: str) -> None:
    if not any(has_permission(context, permission) for permission in permissions):
        raise DomainError("auth.forbidden", "没有执行此操作的权限", status=403)


def role_name(user: User) -> str:
    return (
        user.assigned_role.name
        if user.role_id and user.assigned_role
        else ROLE_NAMES.get(user.role, user.role)
    )


def require_any_permission(*permissions: str) -> Callable[..., AuthContext]:
    def dependency(context: AuthContext = Depends(require_csrf)) -> AuthContext:
        ensure_permission(context, *permissions)
        return context

    return dependency


def validate_user_role(user: User, school: School) -> None:
    if user.role not in ROLE_PERMISSIONS:
        raise DomainError("auth.invalid", "账号角色不可用", status=401)
    if user.role_id and (
        user.assigned_role is None
        or user.assigned_role.school_id != school.id
        or user.assigned_role.base_role != user.role
    ):
        raise DomainError("auth.invalid", "账号角色不可用", status=401)


def stream_authorized(db: Session, context: AuthContext, permission: str) -> bool:
    session = db.get(UserSession, context.session.id)
    user = db.get(User, context.user.id)
    if (
        session is None
        or user is None
        or session.revoked_at is not None
        or session.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
        or not user.active
        or user.must_change_password
        or user.school_id != context.school_id
        or session.school_id != context.school_id
    ):
        return False
    return has_permission(AuthContext(user, context.school, session), permission)
