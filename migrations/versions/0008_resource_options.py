"""Candidate resources and revalidation of old conversational drafts."""

from __future__ import annotations
import sqlalchemy as sa
from alembic import op

revision = "0008_resource_options"
down_revision = "0007_ai_intake_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("course_requirements")}
    if "resource_options" not in columns:
        with op.batch_alter_table("course_requirements") as batch:
            batch.add_column(
                sa.Column("resource_options", sa.JSON(), nullable=False, server_default="{}")
            )
    op.execute(
        sa.text(
            "UPDATE ai_conversion_jobs SET status='awaiting_answer', stage='请重新检查并确认旧版草稿' WHERE mode='intake_session' AND schema_version<3 AND status='ready_for_confirmation'"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("course_requirements") as batch:
        batch.drop_column("resource_options")
