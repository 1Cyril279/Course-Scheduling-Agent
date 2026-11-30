"""Persist replan preservation and version-specific soft constraint decisions."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_collaborative_scheduling"
down_revision = "0010_ai_protocol"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("schedule_plans") as batch:
        batch.add_column(sa.Column("preservation_mode", sa.String(32), nullable=True))
        batch.add_column(sa.Column("base_revision", sa.Integer(), nullable=True))
    with op.batch_alter_table("schedule_versions") as batch:
        batch.add_column(
            sa.Column("strategy_review", sa.JSON(), nullable=False, server_default="{}")
        )


def downgrade() -> None:
    with op.batch_alter_table("schedule_versions") as batch:
        batch.drop_column("strategy_review")
    with op.batch_alter_table("schedule_plans") as batch:
        batch.drop_column("base_revision")
        batch.drop_column("preservation_mode")
