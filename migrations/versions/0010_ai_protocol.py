"""Store the upstream wire protocol independently from the provider preset."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_ai_protocol"
down_revision = "0009_teacher_constraints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_provider_profiles") as batch:
        batch.add_column(
            sa.Column(
                "protocol",
                sa.String(length=32),
                nullable=False,
                server_default="openai_chat",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("ai_provider_profiles") as batch:
        batch.drop_column("protocol")
