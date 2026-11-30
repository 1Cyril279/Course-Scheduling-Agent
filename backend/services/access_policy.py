"""Permission templates and dependencies shared by authentication and account management."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import AccountRole
from backend.shared.errors import DomainError

ROLE_NAMES = {
    "system_admin": "系统管理员",
    "academic_admin": "教务管理员",
    "grade_scheduler": "年级排课员",
    "teacher": "教师",
}
ROLE_LEVELS = {"system_admin": 0, "academic_admin": 1, "grade_scheduler": 2, "teacher": 3}
# Write/import operations expose raw student records in their responses and artifacts.
# Requiring PII permission for those operations closes every alternate read path.
PERMISSIONS: dict[str, tuple[str, str, list[str]]] = {
    "data.view": ("查看基础数据", "基础数据", []),
    "student.pii.view": ("查看学生明细和敏感字段", "基础数据", ["data.view"]),
    "data.manage": ("导入及维护基础数据", "基础数据", ["data.view", "student.pii.view"]),
    "rules.manage": ("查看及管理约束规则", "排课", ["data.view", "student.pii.view"]),
    "schedule.view.all": ("查看范围内课表", "排课", []),
    "schedule.view.published": ("查看已发布总课表", "排课", []),
    "report.export.own": ("导出本人课表", "排课", ["schedule.view.own"]),
    "schedule.view.own": ("查看本人课表", "排课", []),
    "schedule.run": (
        "运行排课及查看任务",
        "排课",
        ["data.view", "student.pii.view", "schedule.view.all"],
    ),
    "schedule.edit": (
        "人工编辑课表",
        "排课",
        ["schedule.view.all", "data.view", "student.pii.view"],
    ),
    "schedule.publish": ("发布课表", "排课", ["schedule.view.all", "student.pii.view"]),
    "report.export": ("导出课表", "排课", ["schedule.view.all"]),
    "ai.convert": ("AI 对话与资料整理", "AI", ["data.view", "student.pii.view"]),
    "ai.provider.personal.manage": ("管理个人 AI 接入", "AI", ["ai.convert"]),
    "account.manage": ("管理下级账号", "账号与安全", []),
    "role.manage": ("配置下级角色", "账号与安全", []),
    "account.audit.view": ("查看账号操作记录", "账号与安全", []),
}
BUSINESS = set(PERMISSIONS) - {
    "schedule.view.own",
    "schedule.view.published",
    "report.export.own",
    "account.manage",
    "role.manage",
    "account.audit.view",
}
ROLE_PERMISSIONS = {
    "system_admin": {"*"},
    "academic_admin": BUSINESS | {"account.manage", "role.manage", "account.audit.view"},
    "grade_scheduler": BUSINESS - {"schedule.publish"},
    "teacher": {"schedule.view.own", "schedule.view.published", "report.export.own"},
}


def validate_permissions(base_role: str, permissions: list[str]) -> set[str]:
    requested = set(permissions)
    if base_role not in ROLE_NAMES or base_role == "system_admin":
        raise DomainError("role.template_invalid", "请选择教务、年级或教师模板", status=422)
    if requested - ROLE_PERMISSIONS[base_role]:
        raise DomainError("role.permissions_invalid", "权限未知或超过模板上限", status=422)
    missing = {
        dependency
        for permission in requested
        for dependency in PERMISSIONS[permission][2]
        if dependency not in requested
    }
    if missing:
        raise DomainError(
            "role.dependencies_missing", "缺少必需权限：" + "、".join(sorted(missing)), status=422
        )
    return requested


def ensure_builtin_roles(db: Session, school_id: str) -> dict[str, AccountRole]:
    roles = {
        role.base_role: role
        for role in db.scalars(
            select(AccountRole).where(
                AccountRole.school_id == school_id, AccountRole.built_in.is_(True)
            )
        )
    }
    for key, name in ROLE_NAMES.items():
        if key not in roles:
            roles[key] = AccountRole(
                school_id=school_id,
                name=name,
                base_role=key,
                permissions=sorted(ROLE_PERMISSIONS[key]),
                built_in=True,
            )
            db.add(roles[key])
    db.flush()
    return roles
