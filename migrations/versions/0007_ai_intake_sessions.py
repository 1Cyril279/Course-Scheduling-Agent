"""Add conversational AI intake state.

Revision ID: 0007_ai_intake_sessions
Revises: 0006_schedule_configuration
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_ai_intake_sessions"
down_revision = "0006_schedule_configuration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {
        item["name"] for item in inspector.get_columns("ai_conversion_jobs")
    }
    additions = (
        ("mode", sa.String(24), False, "conversion"),
        ("semantic_draft", sa.JSON(), False, "{}"),
        ("compiled_plan", sa.JSON(), False, "{}"),
        ("findings", sa.JSON(), False, "[]"),
        ("current_question", sa.JSON(), True, None),
        ("schedule_plan_id", sa.String(36), True, None),
        ("schedule_job_id", sa.String(36), True, None),
        ("confirmed_at", sa.DateTime(timezone=True), True, None),
    )
    with op.batch_alter_table("ai_conversion_jobs") as batch:
        for name, type_, nullable, default in additions:
            if name in columns:
                continue
            batch.add_column(
                sa.Column(
                    name,
                    type_,
                    nullable=nullable,
                    server_default=default,
                )
            )
        if "mode" not in columns:
            batch.create_index("ix_ai_conversion_jobs_mode", ["mode"])
        if "schedule_plan_id" not in columns:
            batch.create_index(
                "ix_ai_conversion_jobs_schedule_plan_id", ["schedule_plan_id"]
            )
        if "schedule_job_id" not in columns:
            batch.create_index(
                "ix_ai_conversion_jobs_schedule_job_id", ["schedule_job_id"]
            )

    if "ai_conversation_messages" not in set(inspector.get_table_names()):
        op.create_table(
            "ai_conversation_messages",
            sa.Column("job_id", sa.String(36), nullable=False),
            sa.Column("role", sa.String(16), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False, server_default="message"),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("content_sha256", sa.String(64), nullable=False),
            sa.Column(
                "contains_sensitive",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("school_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["job_id"], ["ai_conversion_jobs.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["school_id"], ["schools.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_ai_conversation_messages_school_id",
            "ai_conversation_messages",
            ["school_id"],
        )
        op.create_index(
            "ix_ai_conversation_messages_job_id",
            "ai_conversation_messages",
            ["job_id"],
        )
        op.create_index(
            "ix_ai_conversation_messages_content_sha256",
            "ai_conversation_messages",
            ["content_sha256"],
        )
        op.create_index(
            "ix_ai_conversation_job_created",
            "ai_conversation_messages",
            ["job_id", "created_at"],
        )


def downgrade() -> None:
    op.drop_table("ai_conversation_messages")
    with op.batch_alter_table("ai_conversion_jobs") as batch:
        batch.drop_index("ix_ai_conversion_jobs_schedule_job_id")
        batch.drop_index("ix_ai_conversion_jobs_schedule_plan_id")
        batch.drop_index("ix_ai_conversion_jobs_mode")
        for name in (
            "confirmed_at",
            "schedule_job_id",
            "schedule_plan_id",
            "current_question",
            "findings",
            "compiled_plan",
            "semantic_draft",
            "mode",
        ):
            batch.drop_column(name)
