"""Align development databases upgraded by early 0003 revisions."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

revision = "0004_schema_alignment"
down_revision = "0003_security_correctness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    user_indexes = {item["name"] for item in inspector.get_indexes("users")}
    command_indexes = {
        item["name"] for item in inspector.get_indexes("schedule_commands")
    }
    if "ix_users_teacher_id" not in user_indexes:
        op.create_index("ix_users_teacher_id", "users", ["teacher_id"])
    if "ix_schedule_commands_reverts_command_id" not in command_indexes:
        op.create_index(
            "ix_schedule_commands_reverts_command_id",
            "schedule_commands",
            ["reverts_command_id"],
        )

    teacher_foreign_key = next(
        (
            item
            for item in inspector.get_foreign_keys("users")
            if item["constrained_columns"] == ["teacher_id"]
        ),
        None,
    )
    ondelete = (
        str(teacher_foreign_key.get("options", {}).get("ondelete", "")).upper()
        if teacher_foreign_key
        else ""
    )
    if teacher_foreign_key and ondelete != "SET NULL":
        with op.batch_alter_table("users") as batch:
            batch.drop_constraint(
                str(teacher_foreign_key["name"]),
                type_="foreignkey",
            )
            batch.create_foreign_key(
                "fk_users_teacher_id_teachers",
                "teachers",
                ["teacher_id"],
                ["id"],
                ondelete="SET NULL",
            )


def downgrade() -> None:
    raise RuntimeError("0004_schema_alignment is intentionally irreversible")
