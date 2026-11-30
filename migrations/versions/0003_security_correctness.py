"""Compatibility upgrade for pre-squash development databases."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0003_security_correctness"
down_revision = "0002_ai_intake"
branch_labels = None
depends_on = None


def _columns(table_name: str) -> set[str]:
    return {
        str(item["name"])
        for item in inspect(op.get_bind()).get_columns(table_name)
    }


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "teacher_id" not in _columns("users"):
        with op.batch_alter_table("users") as batch:
            batch.add_column(sa.Column("teacher_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_users_teacher_id_teachers",
                "teachers",
                ["teacher_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_index("ix_users_teacher_id", ["teacher_id"])
    if "effective_from" not in _columns("schedule_plans"):
        op.add_column(
            "schedule_plans",
            sa.Column("effective_from", sa.Date(), nullable=True),
        )
    if "effective_to" not in _columns("schedule_plans"):
        op.add_column(
            "schedule_plans",
            sa.Column("effective_to", sa.Date(), nullable=True),
        )
    if "event_sequence" not in _columns("schedule_jobs"):
        op.add_column(
            "schedule_jobs",
            sa.Column(
                "event_sequence",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
    if "validation_version" not in _columns("schedule_versions"):
        op.add_column(
            "schedule_versions",
            sa.Column(
                "validation_version",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
    if "validation_report" not in _columns("schedule_versions"):
        op.add_column(
            "schedule_versions",
            sa.Column(
                "validation_report",
                sa.JSON(),
                nullable=False,
                server_default="{}",
            ),
        )
    if "reverts_command_id" not in _columns("schedule_commands"):
        with op.batch_alter_table("schedule_commands") as batch:
            batch.add_column(
                sa.Column("reverts_command_id", sa.String(36), nullable=True)
            )
            batch.create_foreign_key(
                "fk_schedule_commands_reverts_command_id",
                "schedule_commands",
                ["reverts_command_id"],
                ["id"],
            )
            batch.create_unique_constraint(
                "uq_schedule_commands_reverts_command_id",
                ["reverts_command_id"],
            )
            batch.create_index(
                "ix_schedule_commands_reverts_command_id",
                ["reverts_command_id"],
            )
    if "event_sequence" not in _columns("ai_conversion_jobs"):
        op.add_column(
            "ai_conversion_jobs",
            sa.Column(
                "event_sequence",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
    if "worker_claim" not in _columns("ai_conversion_jobs"):
        op.add_column(
            "ai_conversion_jobs",
            sa.Column("worker_claim", sa.String(36), nullable=True),
        )
        op.create_index(
            "ix_ai_conversion_jobs_worker_claim",
            "ai_conversion_jobs",
            ["worker_claim"],
        )
    if "idempotency_records" not in tables:
        op.create_table(
            "idempotency_records",
            sa.Column("actor_id", sa.String(36), nullable=False),
            sa.Column("operation", sa.String(80), nullable=False),
            sa.Column("idempotency_key", sa.String(120), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("resource_type", sa.String(64), nullable=False),
            sa.Column("resource_id", sa.String(36), nullable=True),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("school_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
            sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "school_id",
                "actor_id",
                "operation",
                "idempotency_key",
                name="uq_idempotency_operation_key",
            ),
        )
        op.create_index(
            "ix_idempotency_records_actor_id",
            "idempotency_records",
            ["actor_id"],
        )
        op.create_index(
            "ix_idempotency_records_resource_id",
            "idempotency_records",
            ["resource_id"],
        )
        op.create_index(
            "ix_idempotency_records_school_id",
            "idempotency_records",
            ["school_id"],
        )
        if op.get_bind().dialect.name == "postgresql":
            op.execute(
                'ALTER TABLE "idempotency_records" ENABLE ROW LEVEL SECURITY'
            )
            op.execute(
                'ALTER TABLE "idempotency_records" FORCE ROW LEVEL SECURITY'
            )
            op.execute(
                'CREATE POLICY "idempotency_records_school_isolation" '
                'ON "idempotency_records" '
                "USING (school_id::text = current_setting('app.school_id', true)) "
                "WITH CHECK (school_id::text = current_setting('app.school_id', true))"
            )


def downgrade() -> None:
    # The project explicitly treats this as a pre-production compatibility
    # upgrade. Downgrading would discard security and audit data.
    raise RuntimeError("0003_security_correctness is intentionally irreversible")
