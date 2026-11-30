"""School-scoped account roles and password lifecycle (frozen template snapshot)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0012_account_management"
down_revision = "0011_collaborative_scheduling"
branch_labels = None
depends_on = None

ROLE_NAMES = {
    "system_admin": "系统管理员",
    "academic_admin": "教务管理员",
    "grade_scheduler": "年级排课员",
    "teacher": "教师",
}
TEMPLATES = {
    "system_admin": ["*"],
    "academic_admin": [
        "account.audit.view",
        "account.manage",
        "ai.convert",
        "ai.provider.personal.manage",
        "data.manage",
        "data.view",
        "report.export",
        "role.manage",
        "rules.manage",
        "schedule.edit",
        "schedule.publish",
        "schedule.run",
        "schedule.view.all",
        "student.pii.view",
    ],
    "grade_scheduler": [
        "ai.convert",
        "ai.provider.personal.manage",
        "data.manage",
        "data.view",
        "report.export",
        "rules.manage",
        "schedule.edit",
        "schedule.run",
        "schedule.view.all",
        "student.pii.view",
    ],
    "teacher": ["schedule.view.own"],
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "account_roles" not in inspector.get_table_names():
        op.create_table(
            "account_roles",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "school_id",
                sa.String(36),
                sa.ForeignKey("schools.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("base_role", sa.String(40), nullable=False),
            sa.Column("permissions", sa.JSON(), nullable=False),
            sa.Column("built_in", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_by", sa.String(36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.UniqueConstraint("school_id", "name"),
        )
        op.create_index("ix_account_roles_school_id", "account_roles", ["school_id"])
    columns = {column["name"] for column in sa.inspect(bind).get_columns("users")}
    with op.batch_alter_table("users") as batch:
        if "role_id" not in columns:
            batch.add_column(sa.Column("role_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_users_account_role", "account_roles", ["role_id"], ["id"], ondelete="RESTRICT"
            )
            batch.create_index("ix_users_role_id", ["role_id"])
        if "must_change_password" not in columns:
            batch.add_column(
                sa.Column(
                    "must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()
                )
            )
        if "last_login_at" not in columns:
            batch.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    roles = sa.table(
        "account_roles",
        sa.column("id"),
        sa.column("school_id"),
        sa.column("name"),
        sa.column("base_role"),
        sa.column("permissions", sa.JSON()),
        sa.column("built_in"),
        sa.column("created_by"),
        sa.column("created_at"),
        sa.column("updated_at"),
        sa.column("revision"),
    )
    now = datetime.now(UTC)
    for school_id in bind.execute(sa.text("SELECT id FROM schools")).scalars():
        if bind.dialect.name == "postgresql":
            bind.execute(
                sa.text("SELECT set_config('app.school_id', :id, true)"), {"id": school_id}
            )
        for base_role, name in ROLE_NAMES.items():
            role_id = bind.execute(
                sa.select(roles.c.id).where(
                    roles.c.school_id == school_id,
                    roles.c.base_role == base_role,
                    roles.c.built_in == sa.true(),
                )
            ).scalar()
            if not role_id:
                role_id = str(uuid.uuid4())
                bind.execute(
                    roles.insert().values(
                        id=role_id,
                        school_id=school_id,
                        name=name,
                        base_role=base_role,
                        permissions=TEMPLATES[base_role],
                        built_in=True,
                        created_by=None,
                        created_at=now,
                        updated_at=now,
                        revision=1,
                    )
                )
            legacy_roles = [base_role]
            if base_role == "system_admin":
                legacy_roles.append("admin")
            if base_role == "academic_admin":
                legacy_roles.append("school_admin")
            users = sa.table(
                "users", sa.column("role_id"), sa.column("role"), sa.column("school_id")
            )
            bind.execute(
                users.update()
                .where(
                    users.c.school_id == school_id,
                    users.c.role.in_(legacy_roles),
                    users.c.role_id.is_(None),
                )
                .values(role_id=role_id, role=base_role)
            )
    if bind.dialect.name == "postgresql":
        op.execute('ALTER TABLE "account_roles" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "account_roles" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY "account_roles_school_isolation" ON "account_roles" '
            "USING (school_id::text = current_setting('app.school_id', true)) "
            "WITH CHECK (school_id::text = current_setting('app.school_id', true))"
        )


def downgrade() -> None:
    raise RuntimeError("Account security history must be preserved; restore a backup to roll back")
