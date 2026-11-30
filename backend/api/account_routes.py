from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.api.account_schemas import (
    AccountAuditList,
    AccountAuditView,
    AccountCreate,
    AccountCredentials,
    AccountList,
    AccountOptions,
    AccountPatch,
    AccountView,
    BatchCredentials,
    BatchPreview,
    BatchRequest,
    PasswordChange,
    PermissionCatalog,
    PermissionView,
    RevisionRequest,
    RoleCreate,
    RolePatch,
    RoleTemplate,
    RoleView,
    TeacherOption,
)
from backend.api.schemas import MeResponse, UserAccessView, UserTeacherLinkRequest
from backend.api.security import (
    AuthContext,
    create_user_session,
    granted_permissions,
    has_permission,
    hash_password,
    require_any_permission,
    require_permission,
    require_session_csrf,
    role_name,
    verify_password,
)
from backend.infrastructure.database import get_db
from backend.infrastructure.models import AccountRole, AuditLog, Teacher, User
from backend.services.access_policy import (
    PERMISSIONS,
    ROLE_NAMES,
    ROLE_PERMISSIONS,
    validate_permissions,
)
from backend.services.account_batch import (
    MIME,
    credential_file,
    parse_file,
    preview,
    template_bytes,
)
from backend.services.accounts import (
    account_snapshot,
    assert_last_admin,
    assert_manager,
    assert_revision,
    can_manage,
    delegable_permissions,
    ensure_management_permission,
    get_role,
    get_user,
    known_grades,
    lock_accounts,
    revoke_sessions,
    role_permissions,
    user_permissions,
    validate_scope,
)
from backend.services.audit import audit
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

router = APIRouter(prefix="/api/v1", tags=["账号与安全"])


def _view(db: Session, context: AuthContext, user: User) -> AccountView:
    teacher = db.get(Teacher, user.teacher_id) if user.teacher_id else None
    return AccountView(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        role_id=user.role_id,
        role_name=role_name(user),
        permissions=sorted(user_permissions(user)),
        grade_scope=user.grade_scope,
        teacher_id=user.teacher_id,
        teacher_name=teacher.name if teacher and teacher.school_id == context.school_id else None,
        active=user.active,
        must_change_password=user.must_change_password,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        revision=user.revision,
        manageable=user.id != context.user.id
        and can_manage(context, user.role, user_permissions(user)),
    )


def _role_view(db: Session, context: AuthContext, role: AccountRole) -> RoleView:
    permitted = can_manage(context, role.base_role, role_permissions(role))
    count = (
        db.scalar(
            select(func.count(User.id)).where(
                User.school_id == context.school_id, User.role_id == role.id
            )
        )
        or 0
    )
    return RoleView(
        id=role.id,
        name=role.name,
        base_role=role.base_role,
        permissions=sorted(role_permissions(role)),
        built_in=role.built_in,
        created_by=role.created_by,
        revision=role.revision,
        user_count=count,
        editable=not role.built_in and permitted and has_permission(context, "role.manage"),
        assignable=permitted and has_permission(context, "account.manage"),
    )


def _audit(
    db: Session,
    context: AuthContext,
    request: Request,
    action: str,
    entity: User | AccountRole,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action=action,
        entity_type="user" if isinstance(entity, User) else "role",
        entity_id=entity.id,
        trace_id=str(request.state.trace_id),
        before=before,
        after=after,
    )


def _role_snapshot(role: AccountRole) -> dict[str, Any]:
    return {
        "name": role.name,
        "base_role": role.base_role,
        "permissions": sorted(role_permissions(role)),
    }


def _name(value: str) -> str:
    name = value.strip()
    if not name:
        raise DomainError("account.name_empty", "名称不能为空", status=422)
    return name


@router.get("/users", response_model=AccountList)
def list_users(
    q: str = Query(default="", max_length=120),
    role_id: str | None = None,
    active: bool | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> AccountList:
    query = select(User).where(User.school_id == context.school_id)
    if role_id:
        query = query.where(User.role_id == role_id)
    if active is not None:
        query = query.where(User.active == active)
    if q.strip():
        pattern = (
            "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        )
        query = query.where(
            User.username.ilike(pattern, escape="\\")
            | User.display_name.ilike(pattern, escape="\\")
        )
    rows = [
        user
        for user in db.scalars(query.order_by(User.created_at.desc(), User.id))
        if can_manage(context, user.role, user_permissions(user))
    ]
    return AccountList(
        items=[_view(db, context, user) for user in rows[offset : offset + limit]], total=len(rows)
    )


@router.get("/users/options", response_model=AccountOptions)
def account_options(
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> AccountOptions:
    teachers = db.scalars(
        select(Teacher)
        .where(Teacher.school_id == context.school_id, Teacher.active.is_(True))
        .order_by(Teacher.name, Teacher.id)
    )
    linked = {
        item.teacher_id: item.username
        for item in db.scalars(
            select(User).where(User.school_id == context.school_id, User.teacher_id.is_not(None))
        )
    }
    return AccountOptions(
        grades=sorted(known_grades(db, context.school_id)),
        teachers=[
            TeacherOption(
                id=teacher.id,
                name=teacher.name,
                employee_no=teacher.employee_no,
                existing_account_username=linked.get(teacher.id),
            )
            for teacher in teachers
        ],
    )


@router.get("/users/batch/template")
def batch_template(
    context: AuthContext = Depends(require_permission("account.manage")),
) -> Response:
    return Response(
        template_bytes(),
        media_type=MIME,
        headers={
            "Content-Disposition": 'attachment; filename="account-template.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/users/batch/preview", response_model=BatchPreview)
def batch_preview(
    payload: BatchRequest,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> BatchPreview:
    return preview(db, context, payload.rows)


@router.post("/users/batch/preview-file", response_model=BatchPreview)
def batch_preview_file(
    file: UploadFile = File(...),
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> BatchPreview:
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise DomainError("account.batch_file_invalid", "请上传xlsx模板", status=422)
    content = file.file.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise DomainError("account.batch_file_invalid", "文件不能超过2MB", status=422)
    return preview(db, context, parse_file(content))


@router.post("/users/batch", response_model=BatchCredentials, status_code=201)
def create_batch(
    payload: BatchRequest,
    request: Request,
    response: Response,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> BatchCredentials:
    lock_accounts(db, context)
    ensure_management_permission(context, "account.manage")
    result = preview(db, context, payload.rows)
    if not result.valid:
        raise DomainError(
            "account.batch_invalid",
            "批次校验失败，未创建任何账号",
            status=409,
            field_errors={
                str(item.row_number): list(item.errors.values())
                for item in result.rows
                if item.errors
            },
        )
    if any(row.role_revision is None for row in payload.rows):
        raise DomainError("account.batch_preview_required", "请先预检，再提交账号", status=409)
    items = []
    for item in result.rows:
        row = item.data
        role = get_role(db, context, row.role_id or "")
        password = secrets.token_urlsafe(18)
        user = User(
            school_id=context.school_id,
            username=row.username,
            display_name=row.display_name,
            role=role.base_role,
            assigned_role=role,
            grade_scope=row.grade_scope,
            teacher_id=row.teacher_id,
            active=row.active,
            must_change_password=True,
            password_hash=hash_password(password),
        )
        db.add(user)
        db.flush()
        _audit(
            db,
            context,
            request,
            "account.create",
            user,
            after={**account_snapshot(user), "batch_size": len(result.rows)},
        )
        items.append(AccountCredentials(user=_view(db, context, user), temporary_password=password))
    output = BatchCredentials(
        items=items,
        filename="account-credentials.xlsx",
        content_type=MIME,
        file_base64=credential_file(items),
    )
    audit(
        db,
        school_id=context.school_id,
        actor_id=context.user.id,
        action="account.batch_create",
        entity_type="batch",
        entity_id=items[0].user.id,
        trace_id=str(request.state.trace_id),
        after={"created_count": len(items), "user_ids": [item.user.id for item in items]},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return output


@router.post("/users", response_model=AccountCredentials, status_code=201)
def create_user(
    payload: AccountCreate,
    request: Request,
    response: Response,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> AccountCredentials:
    lock_accounts(db, context)
    ensure_management_permission(context, "account.manage")
    role = get_role(db, context, payload.role_id)
    assert_manager(context, role.base_role, role_permissions(role))
    grades, teacher_id = validate_scope(
        db, context.school_id, role.base_role, payload.grade_scope, payload.teacher_id
    )
    password = secrets.token_urlsafe(18)
    user = User(
        school_id=context.school_id,
        username=payload.username,
        display_name=_name(payload.display_name),
        role=role.base_role,
        assigned_role=role,
        grade_scope=grades,
        teacher_id=teacher_id,
        active=payload.active,
        must_change_password=True,
        password_hash=hash_password(password),
    )
    db.add(user)
    db.flush()
    _audit(db, context, request, "account.create", user, after=account_snapshot(user))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return AccountCredentials(user=_view(db, context, user), temporary_password=password)


@router.patch("/users/{user_id}", response_model=AccountView)
def update_user(
    user_id: str,
    payload: AccountPatch,
    request: Request,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> AccountView:
    lock_accounts(db, context)
    ensure_management_permission(context, "account.manage")
    user = get_user(db, context, user_id)
    assert_revision(user, payload.expected_revision)
    assert_manager(context, user.role, user_permissions(user))
    fields = payload.model_fields_set
    if any(
        getattr(payload, field) is None for field in fields - {"teacher_id", "expected_revision"}
    ):
        raise DomainError("account.null_invalid", "账号字段不能设为空值", status=422)
    role = get_role(db, context, payload.role_id) if payload.role_id else user.assigned_role
    base_role = role.base_role if role else user.role
    permissions = role_permissions(role) if role else user_permissions(user)
    assert_manager(context, base_role, permissions)
    active = payload.active if payload.active is not None else user.active
    assert_last_admin(db, user, base_role, active)
    if user.id == context.user.id and (not active or (role and role.id != user.role_id)):
        raise DomainError("account.self_change", "不能停用自己或改变自己的角色", status=409)
    before = account_snapshot(user)
    grades, teacher_id = validate_scope(
        db,
        context.school_id,
        base_role,
        payload.grade_scope if payload.grade_scope is not None else user.grade_scope,
        payload.teacher_id if "teacher_id" in fields else user.teacher_id,
    )
    if payload.display_name is not None:
        user.display_name = _name(payload.display_name)
    if role:
        user.assigned_role = role
        user.role_id = role.id
    user.role, user.grade_scope, user.teacher_id, user.active = (
        base_role,
        grades,
        teacher_id,
        active,
    )
    user.revision += 1
    after = account_snapshot(user)
    if any(
        before[key] != after[key]
        for key in ("role_id", "base_role", "grade_scope", "teacher_id", "active")
    ):
        revoke_sessions(db, [user.id], context.school_id)
    _audit(db, context, request, "account.update", user, before, after)
    db.commit()
    return _view(db, context, user)


@router.post("/users/{user_id}/reset-password", response_model=AccountCredentials)
def reset_password(
    user_id: str,
    payload: RevisionRequest,
    request: Request,
    response: Response,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> AccountCredentials:
    lock_accounts(db, context)
    ensure_management_permission(context, "account.manage")
    user = get_user(db, context, user_id)
    assert_revision(user, payload.expected_revision)
    assert_manager(context, user.role, user_permissions(user))
    if user.id == context.user.id:
        raise DomainError("account.self_reset", "请在个人安全页面修改自己的密码", status=409)
    before = account_snapshot(user)
    password = secrets.token_urlsafe(18)
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.revision += 1
    revoke_sessions(db, [user.id], context.school_id)
    _audit(db, context, request, "account.reset_password", user, before, account_snapshot(user))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return AccountCredentials(user=_view(db, context, user), temporary_password=password)


@router.patch("/users/{user_id}/teacher-link", response_model=UserAccessView)
def teacher_link(
    user_id: str,
    payload: UserTeacherLinkRequest,
    request: Request,
    context: AuthContext = Depends(require_permission("account.manage")),
    db: Session = Depends(get_db),
) -> User:
    lock_accounts(db, context)
    ensure_management_permission(context, "account.manage")
    user = get_user(db, context, user_id)
    if payload.teacher_id and user.role != "teacher":
        raise DomainError("user.teacher_link_role", "只有教师账号可以绑定教师档案", status=409)
    update_user(
        user_id,
        AccountPatch(expected_revision=payload.expected_revision, teacher_id=payload.teacher_id),
        request,
        context,
        db,
    )
    return get_user(db, context, user_id)


@router.get("/account-permissions", response_model=PermissionCatalog)
def permission_catalog(
    context: AuthContext = Depends(require_any_permission("account.manage", "role.manage")),
) -> PermissionCatalog:
    if context.user.role not in {"system_admin", "academic_admin"}:
        raise DomainError("auth.forbidden", "不能管理账号角色", status=403)
    available = (
        set(PERMISSIONS) if context.user.role == "system_admin" else delegable_permissions(context)
    )
    bases = (
        ["academic_admin", "grade_scheduler", "teacher"]
        if context.user.role == "system_admin"
        else ["grade_scheduler", "teacher"]
    )
    return PermissionCatalog(
        permissions=[
            PermissionView(code=code, name=entry[0], group=entry[1], dependencies=entry[2])
            for code, entry in PERMISSIONS.items()
        ],
        templates=[
            RoleTemplate(
                base_role=base,
                name=ROLE_NAMES[base],
                permissions=sorted(ROLE_PERMISSIONS[base].intersection(available)),
            )
            for base in bases
        ],
    )


@router.get("/account-roles", response_model=list[RoleView])
def list_roles(
    context: AuthContext = Depends(require_any_permission("account.manage", "role.manage")),
    db: Session = Depends(get_db),
) -> list[RoleView]:
    roles = db.scalars(
        select(AccountRole)
        .where(AccountRole.school_id == context.school_id)
        .order_by(AccountRole.built_in.desc(), AccountRole.created_at, AccountRole.id)
    )
    # Templates remain visible even when their full permission set cannot be
    # assigned: the editor can copy and reduce them to the actor's own ceiling.
    return [
        _role_view(db, context, role)
        for role in roles
        if context.user.role == "system_admin"
        or (
            context.user.role == "academic_admin"
            and role.base_role in {"grade_scheduler", "teacher"}
        )
    ]


@router.post("/account-roles", response_model=RoleView, status_code=201)
def create_role(
    payload: RoleCreate,
    request: Request,
    context: AuthContext = Depends(require_permission("role.manage")),
    db: Session = Depends(get_db),
) -> RoleView:
    lock_accounts(db, context)
    ensure_management_permission(context, "role.manage")
    permissions = validate_permissions(payload.base_role, payload.permissions)
    assert_manager(context, payload.base_role, permissions)
    role = AccountRole(
        school_id=context.school_id,
        name=_name(payload.name),
        base_role=payload.base_role,
        permissions=sorted(permissions),
        built_in=False,
        created_by=context.user.id,
    )
    db.add(role)
    db.flush()
    _audit(db, context, request, "role.create", role, after=_role_snapshot(role))
    db.commit()
    return _role_view(db, context, role)


@router.patch("/account-roles/{role_id}", response_model=RoleView)
def update_role(
    role_id: str,
    payload: RolePatch,
    request: Request,
    context: AuthContext = Depends(require_permission("role.manage")),
    db: Session = Depends(get_db),
) -> RoleView:
    lock_accounts(db, context)
    ensure_management_permission(context, "role.manage")
    role = get_role(db, context, role_id)
    assert_revision(role, payload.expected_revision)
    if role.built_in:
        raise DomainError("role.builtin", "内置角色不可修改", status=409)
    assert_manager(context, role.base_role, role_permissions(role))
    permissions = validate_permissions(role.base_role, payload.permissions)
    assert_manager(context, role.base_role, permissions)
    before = _role_snapshot(role)
    role.name, role.permissions = _name(payload.name), sorted(permissions)
    role.revision += 1
    if before["permissions"] != role.permissions:
        users = list(
            db.scalars(
                select(User).where(User.role_id == role.id, User.school_id == context.school_id)
            )
        )
        for user in users:
            user.revision += 1
        revoke_sessions(db, [user.id for user in users], context.school_id)
    _audit(db, context, request, "role.update", role, before, _role_snapshot(role))
    db.commit()
    return _role_view(db, context, role)


@router.delete("/account-roles/{role_id}", status_code=204)
def delete_role(
    role_id: str,
    payload: RevisionRequest,
    request: Request,
    context: AuthContext = Depends(require_permission("role.manage")),
    db: Session = Depends(get_db),
) -> None:
    lock_accounts(db, context)
    ensure_management_permission(context, "role.manage")
    role = get_role(db, context, role_id)
    assert_revision(role, payload.expected_revision)
    if role.built_in:
        raise DomainError("role.builtin", "内置角色不可删除", status=409)
    assert_manager(context, role.base_role, role_permissions(role))
    if db.scalar(select(User.id).where(User.role_id == role.id).limit(1)):
        raise DomainError("role.in_use", "角色仍有账号使用，不能删除", status=409)
    _audit(db, context, request, "role.delete", role, before=_role_snapshot(role))
    db.delete(role)
    db.commit()


def _audit_visible(db: Session, context: AuthContext, row: AuditLog) -> bool:
    if context.user.role == "system_admin":
        return True
    if context.user.role != "academic_admin":
        return False
    if row.entity_type == "batch":
        identifiers = (row.after or {}).get("user_ids", [])
        users = list(
            db.scalars(
                select(User).where(User.school_id == context.school_id, User.id.in_(identifiers))
            )
        )
        return len(users) == len(identifiers) and all(
            can_manage(context, user.role, user_permissions(user)) for user in users
        )
    if row.entity_type == "user":
        user = db.get(User, row.entity_id) if row.entity_id else None
        if user and (
            user.school_id != context.school_id
            or not can_manage(context, user.role, user_permissions(user))
        ):
            return row.action == "account.password_change" and user.id == context.user.id
    snapshots = [snapshot for snapshot in (row.before, row.after) if snapshot]
    return bool(snapshots) and all(
        can_manage(
            context, str(snapshot.get("base_role", "")), set(snapshot.get("permissions", []))
        )
        for snapshot in snapshots
    )


@router.get("/account-audit", response_model=AccountAuditList)
def account_audit(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    context: AuthContext = Depends(require_permission("account.audit.view")),
    db: Session = Depends(get_db),
) -> AccountAuditList:
    rows = [
        row
        for row in db.scalars(
            select(AuditLog)
            .where(
                AuditLog.school_id == context.school_id,
                (AuditLog.action.like("account.%") | AuditLog.action.like("role.%")),
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id)
        )
        if _audit_visible(db, context, row)
    ]
    items = []
    for row in rows[offset : offset + limit]:
        actor = db.get(User, row.actor_id) if row.actor_id else None
        items.append(
            AccountAuditView(
                id=row.id,
                actor_name=actor.display_name
                if actor and actor.school_id == context.school_id
                else "系统",
                action=row.action,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                before=row.before,
                after=row.after,
                created_at=row.created_at,
            )
        )
    return AccountAuditList(items=items, total=len(rows))


@router.post("/auth/password", response_model=MeResponse)
def change_password(
    payload: PasswordChange,
    request: Request,
    response: Response,
    context: AuthContext = Depends(require_session_csrf),
    db: Session = Depends(get_db),
) -> MeResponse:
    lock_accounts(db, context)
    user = context.user
    if not verify_password(user.password_hash, payload.current_password):
        raise DomainError("auth.password_invalid", "当前密码错误", status=422)
    if payload.current_password == payload.new_password:
        raise DomainError("auth.password_reused", "新密码不能与当前密码相同", status=422)
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    user.revision += 1
    revoke_sessions(db, [user.id], context.school_id)
    session, token = create_user_session(db, user)
    _audit(db, context, request, "account.password_change", user, after=account_snapshot(user))
    db.commit()
    settings = get_settings()
    response.set_cookie(
        "scheduler_session",
        token,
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
    response.headers["Cache-Control"] = "no-store"
    return MeResponse(
        id=user.id,
        school_id=context.school_id,
        school_name=context.school.name,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        role_id=user.role_id,
        role_name=role_name(user),
        grade_scope=user.grade_scope,
        teacher_id=user.teacher_id,
        permissions=sorted(granted_permissions(context)),
        must_change_password=False,
        csrf_token=session.csrf_token,
    )
