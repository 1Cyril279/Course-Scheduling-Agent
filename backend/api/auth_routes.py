from __future__ import annotations

from datetime import UTC, datetime

from fastapi import (
    APIRouter,
    Depends,
    Response,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.api.schemas import (
    LoginRequest,
    MeResponse,
    TermView,
)
from backend.api.security import (
    AuthContext,
    create_user_session,
    get_auth_context,
    get_session_context,
    granted_permissions,
    require_session_csrf,
    role_name,
    validate_user_role,
    verify_password,
)
from backend.infrastructure.database import get_db, set_tenant
from backend.infrastructure.models import (
    School,
    Term,
    User,
)
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1")


@router.post("/auth/login", response_model=MeResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> MeResponse:
    query = select(User).where(User.username == payload.username, User.active.is_(True))
    if payload.school_id:
        query = query.where(User.school_id == payload.school_id)
    users = list(db.scalars(query))
    matches = [item for item in users if verify_password(item.password_hash, payload.password)]
    if not matches:
        raise DomainError("auth.credentials", "用户名或密码错误", status=401)
    if len(matches) > 1:
        raise DomainError(
            "auth.school_required",
            "该用户名属于多个学校，请选择学校后登录",
            status=409,
        )
    user = matches[0]
    school = db.get(School, user.school_id)
    if school is None:
        raise DomainError("auth.school_missing", "学校数据不存在", status=500)
    db.execute(text("UPDATE schools SET id = id WHERE id = :id"), {"id": school.id})
    db.refresh(user)
    if not user.active or not verify_password(user.password_hash, payload.password):
        raise DomainError("auth.credentials", "用户名或密码错误", status=401)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        set_tenant(db, school.id)
    validate_user_role(user, school)
    user.last_login_at = datetime.now(UTC)
    session, raw_token = create_user_session(db, user)
    db.commit()
    settings = get_settings()
    response.set_cookie(
        "scheduler_session",
        raw_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_hours * 3600,
        path="/",
    )
    response.set_cookie(
        "scheduler_csrf",
        session.csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_hours * 3600,
        path="/",
    )
    return MeResponse(
        id=user.id,
        school_id=school.id,
        school_name=school.name,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        role_id=user.role_id,
        role_name=role_name(user),
        must_change_password=user.must_change_password,
        grade_scope=user.grade_scope,
        teacher_id=user.teacher_id,
        permissions=sorted(granted_permissions(AuthContext(user, school, session))),
        csrf_token=session.csrf_token,
    )


@router.post("/auth/logout", status_code=204)
def logout(
    response: Response,
    context: AuthContext = Depends(require_session_csrf),
    db: Session = Depends(get_db),
) -> None:
    context.session.revoked_at = datetime.now(UTC)
    db.commit()
    response.delete_cookie("scheduler_session", path="/")
    response.delete_cookie("scheduler_csrf", path="/")


@router.get("/me", response_model=MeResponse)
def me(context: AuthContext = Depends(get_session_context)) -> MeResponse:
    return MeResponse(
        id=context.user.id,
        school_id=context.school.id,
        school_name=context.school.name,
        username=context.user.username,
        display_name=context.user.display_name,
        role=context.user.role,
        role_id=context.user.role_id,
        role_name=role_name(context.user),
        must_change_password=context.user.must_change_password,
        grade_scope=context.user.grade_scope,
        teacher_id=context.user.teacher_id,
        permissions=sorted(granted_permissions(context)),
        csrf_token=context.session.csrf_token,
    )


@router.get("/terms", response_model=list[TermView])
def list_terms(
    context: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[Term]:
    return list(
        db.scalars(
            select(Term).where(Term.school_id == context.school_id).order_by(Term.starts_on.desc())
        )
    )
