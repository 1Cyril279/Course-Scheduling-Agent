"""Initialize one real school/admin; never seed demo records or reset passwords."""

from __future__ import annotations

import argparse
import getpass
import os
import stat
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.security import hash_password
from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import School, User
from backend.services.access_policy import ensure_builtin_roles


def bootstrap(db: Session, school_id: str, name: str, username: str, password: str) -> bool:
    school_id = str(UUID(school_id))
    if not name.strip() or not username.strip() or len(password) < 12:
        raise ValueError("学校、用户名不能为空，初始密码至少12个字符")
    set_tenant(db, school_id)
    school = db.scalar(select(School).where(School.id == school_id).with_for_update())
    if school is not None:
        if school.name != name:
            raise ValueError("学校ID已存在但名称不同；未修改现有记录")
        users = list(db.scalars(select(User).where(User.school_id == school_id)))
        if users:
            if any(u.username == username and u.role == "system_admin" and u.active for u in users):
                return False
            raise ValueError("学校已存在账号，不能通过初始化命令更改管理员")
    else:
        school = School(id=school_id, name=name, timezone="Asia/Shanghai")
        db.add(school)
        db.flush()
    roles = ensure_builtin_roles(db, school_id)
    db.add(
        User(
            school_id=school_id,
            username=username,
            display_name="系统管理员",
            role="system_admin",
            role_id=roles["system_admin"].id,
            password_hash=hash_password(password),
            must_change_password=True,
            grade_scope=[],
        )
    )
    db.flush()
    return True


def read_password(path: Path | None) -> str:
    if path is None:
        first = getpass.getpass("初始管理员密码（至少12个字符）：")
        if first != getpass.getpass("再次输入："):
            raise ValueError("两次密码不同")
        return first
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("密码文件仅允许所有者读取，请使用 chmod 600")
    if info.st_uid != os.getuid():
        raise ValueError("密码文件必须属于当前用户")
    return path.read_text().strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--school-id", required=True)
    parser.add_argument("--school-name", required=True)
    parser.add_argument("--admin-username", required=True)
    parser.add_argument("--password-file", type=Path)
    args = parser.parse_args()
    password = read_password(args.password_file)
    with SessionLocal.begin() as db:
        created = bootstrap(db, args.school_id, args.school_name, args.admin_username, password)
    print("学校和管理员已创建；首次登录必须改密" if created else "学校与管理员已存在；未重置密码")


if __name__ == "__main__":
    main()
