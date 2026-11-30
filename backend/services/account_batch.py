"""Transient, atomic account batches. Plaintext credentials are never persisted."""

from __future__ import annotations

import base64
from io import BytesIO
from typing import Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.account_schemas import BatchPreview, BatchPreviewRow, BatchRow
from backend.api.security import AuthContext
from backend.infrastructure.models import AccountRole, Teacher, User
from backend.services.access_policy import PERMISSIONS
from backend.services.accounts import assert_manager, role_permissions, validate_scope
from backend.shared.errors import DomainError

HEADERS = ["账号", "姓名", "角色", "授权年级", "教师工号", "启用状态"]
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook_bytes(headers: list[str], rows: list[list[Any]], title: str) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = title
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                # Store literal text in OOXML. Prefixing an apostrophe changes
                # generated passwords beginning with '-' when copied from Excel.
                cell.data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = 26
    sheet.freeze_panes = "A2"
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def template_bytes() -> bytes:
    workbook = load_workbook(BytesIO(workbook_bytes(HEADERS, [], "账号")))
    sheet = workbook.create_sheet("填写说明")
    for line in [
        "最多200行；首张表保持列名不变。账号和姓名必填。",
        "角色默认教师，填写本校角色名称。",
        "授权年级以分号分隔；年级角色至少填写一个年级。",
        "教师工号可空；暂未绑定的教师不能下载本人课表。",
        "启用状态填写启用或停用；留空默认为启用。",
    ]:
        sheet.append([line])
    sheet.column_dimensions["A"].width = 85
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def parse_file(content: bytes) -> list[BatchRow]:
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 32 * 1024 * 1024:
                raise DomainError("account.batch_file_invalid", "表格解压后过大", status=422)
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        sheet = workbook.worksheets[0]
        if sheet.max_row and sheet.max_row > 201:
            raise DomainError("account.batch_limit", "模板最多200行账号，请删除多余行", status=422)
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator, ())
        if list(header[:6]) != HEADERS or any(value is not None for value in header[6:]):
            raise DomainError(
                "account.batch_file_invalid",
                "请使用账号导入模板，保持六个列名及顺序不变",
                status=422,
            )
        rows: list[BatchRow] = []
        for values in iterator:
            if not any(value is not None and str(value).strip() for value in values):
                continue
            if len(rows) >= 200:
                raise DomainError("account.batch_limit", "每批最多200个账号", status=422)
            cells = [str(value).strip() if value is not None else "" for value in values[:6]]
            cells += [""] * (6 - len(cells))
            username, name, role, grades, employee, active = cells
            rows.append(
                BatchRow(
                    username=username,
                    display_name=name,
                    role_name=role or "教师",
                    grade_scope=[
                        item.strip()
                        for item in grades.replace("；", ";").split(";")
                        if item.strip()
                    ],
                    teacher_employee_no=employee or None,
                    active=active != "停用",
                    input_error="启用状态须为启用或停用"
                    if active not in {"", "启用", "停用"}
                    else None,
                )
            )
        workbook.close()
        if not rows:
            raise DomainError("account.batch_empty", "表格中没有账号", status=422)
        return rows
    except DomainError:
        raise
    except (
        BadZipFile,
        ParseError,
        ValueError,
        KeyError,
        OSError,
        IndexError,
        InvalidFileException,
        ValidationError,
    ) as error:
        raise DomainError(
            "account.batch_file_invalid", "无法读取表格，请上传有效的xlsx模板", status=422
        ) from error


def preview(db: Session, context: AuthContext, rows: list[BatchRow]) -> BatchPreview:
    import re

    roles = list(db.scalars(select(AccountRole).where(AccountRole.school_id == context.school_id)))
    teachers = list(db.scalars(select(Teacher).where(Teacher.school_id == context.school_id)))
    by_id = {item.id: item for item in roles}
    by_name = {item.name: item for item in roles}
    teacher_by_no = {item.employee_no: item for item in teachers}
    existing = set(db.scalars(select(User.username).where(User.school_id == context.school_id)))
    names = [row.username.strip() for row in rows]
    result = []
    for index, source in enumerate(rows, start=1):
        row = source.model_copy(deep=True)
        row.username = row.username.strip()
        row.display_name = row.display_name.strip()
        errors: dict[str, str] = {}
        if row.input_error:
            errors["active"] = row.input_error
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,80}", row.username):
            errors["username"] = "账号须为1–80位字母、数字或 . _ @ -"
        elif row.username in existing or names.count(row.username) > 1:
            errors["username"] = "本校账号已存在或批内重复"
        if not 1 <= len(row.display_name) <= 120:
            errors["display_name"] = "姓名须为1–120个字符"
        role = by_id.get(row.role_id or "") if row.role_id else by_name.get(row.role_name or "教师")
        if role is None:
            errors["role"] = "角色不存在或不属于本校"
        permissions: list[str] = []
        if role is not None:
            row.role_id, row.role_name = role.id, role.name
            if row.role_revision is not None and row.role_revision != role.revision:
                errors["role"] = "角色已变化，请重新预检"
            row.role_revision = role.revision
            permissions = sorted(role_permissions(role))
            try:
                assert_manager(context, role.base_role, set(permissions))
                if row.teacher_employee_no:
                    teacher = teacher_by_no.get(row.teacher_employee_no)
                    if teacher is None:
                        raise DomainError(
                            "account.teacher_invalid", "教师工号不存在或不属于本校", status=422
                        )
                    row.teacher_id = teacher.id
                row.grade_scope, row.teacher_id = validate_scope(
                    db, context.school_id, role.base_role, row.grade_scope, row.teacher_id
                )
            except DomainError as error:
                errors["scope"] = str(error)
        result.append(
            BatchPreviewRow(row_number=index, data=row, permissions=permissions, errors=errors)
        )
    return BatchPreview(rows=result, valid=not any(row.errors for row in result))


def credential_file(items: list[Any]) -> str:
    headers = [
        "账号",
        "姓名",
        "临时密码",
        "角色",
        "权限名称",
        "权限代码",
        "授权年级",
        "绑定教师",
        "启用状态",
    ]
    rows = [
        [
            item.user.username,
            item.user.display_name,
            item.temporary_password,
            item.user.role_name,
            "；".join(
                PERMISSIONS[code][0] if code in PERMISSIONS else "全部权限"
                for code in item.user.permissions
            ),
            ";".join(item.user.permissions),
            "；".join(item.user.grade_scope),
            item.user.teacher_name or "未绑定",
            "启用" if item.user.active else "停用",
        ]
        for item in items
    ]
    return base64.b64encode(workbook_bytes(headers, rows, "批量账号凭据")).decode("ascii")
