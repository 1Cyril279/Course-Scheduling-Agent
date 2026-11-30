"""Make schedule job event sequencing unique.

Revision ID: 0005_atomic_event_sequence
Revises: 0004_schema_alignment
"""

from __future__ import annotations

from alembic import op

revision = "0005_atomic_event_sequence"
down_revision = "0004_schema_alignment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_job_events_job_sequence",
        "job_events",
        ["job_id", "sequence"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_job_events_job_sequence", table_name="job_events")
