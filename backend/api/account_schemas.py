from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BaseRole = Literal["system_admin", "academic_admin", "grade_scheduler", "teacher"]


class AccountView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    username: str
    display_name: str
    role: BaseRole
    role_id: str | None
    role_name: str
    permissions: list[str]
    grade_scope: list[str]
    teacher_id: str | None
    teacher_name: str | None
    active: bool
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime
    revision: int
    manageable: bool


class AccountList(BaseModel):
    items: list[AccountView]
    total: int


class AccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.@-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    role_id: str
    grade_scope: list[str] = Field(default_factory=list)
    teacher_id: str | None = None
    active: bool = True


class AccountPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    role_id: str | None = None
    grade_scope: list[str] | None = None
    teacher_id: str | None = None
    active: bool | None = None


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)


class AccountCredentials(BaseModel):
    user: AccountView
    temporary_password: str


class RoleView(BaseModel):
    id: str
    name: str
    base_role: BaseRole
    permissions: list[str]
    built_in: bool
    created_by: str | None
    revision: int
    user_count: int
    editable: bool
    assignable: bool


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    base_role: BaseRole
    permissions: list[str] = Field(default_factory=list)


class RolePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=120)
    permissions: list[str]


class PermissionView(BaseModel):
    code: str
    name: str
    group: str
    dependencies: list[str]


class RoleTemplate(BaseModel):
    base_role: BaseRole
    name: str
    permissions: list[str]


class PermissionCatalog(BaseModel):
    permissions: list[PermissionView]
    templates: list[RoleTemplate]


class TeacherOption(BaseModel):
    existing_account_username: str | None = None
    id: str
    name: str
    employee_no: str


class AccountOptions(BaseModel):
    grades: list[str]
    teachers: list[TeacherOption]


class AccountAuditView(BaseModel):
    id: str
    actor_name: str
    action: str
    entity_type: str
    entity_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    created_at: datetime


class AccountAuditList(BaseModel):
    items: list[AccountAuditView]
    total: int


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class BatchRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(max_length=200)
    display_name: str = Field(max_length=200)
    role_id: str | None = None
    role_name: str | None = None
    role_revision: int | None = None
    grade_scope: list[str] = Field(default_factory=list)
    teacher_id: str | None = None
    teacher_employee_no: str | None = None
    active: bool = True
    input_error: str | None = None


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[BatchRow] = Field(min_length=1, max_length=200)


class BatchPreviewRow(BaseModel):
    row_number: int
    data: BatchRow
    permissions: list[str]
    errors: dict[str, str]


class BatchPreview(BaseModel):
    rows: list[BatchPreviewRow]
    valid: bool


class BatchCredentials(BaseModel):
    items: list[AccountCredentials]
    filename: str
    content_type: str
    file_base64: str
