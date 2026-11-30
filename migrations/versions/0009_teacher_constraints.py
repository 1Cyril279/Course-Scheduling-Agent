"""Teacher scheduling constraints and import source provenance."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_teacher_constraints"
down_revision = "0008_resource_options"
branch_labels = None
depends_on = None

_PROVENANCE_TABLES = ("admin_classes", "students")


def _teacher_columns() -> tuple[sa.Column, ...]:
    """Fresh Column objects; a Column instance cannot join two Table objects."""
    return (
        sa.Column("preferred_slots", sa.JSON(), nullable=False, server_default="[]"),
        # Declared workload, deliberately separate from weekly_capacity: the school
        # states how much a teacher works, not how much they may be scheduled.
        sa.Column("declared_weekly_periods", sa.Integer(), nullable=True),
        sa.Column("max_daily_periods", sa.Integer(), nullable=True),
        sa.Column("max_consecutive_periods", sa.Integer(), nullable=True),
        sa.Column("allow_double_period", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("source_profile", sa.JSON(), nullable=False, server_default="{}"),
    )


def _provenance_column() -> sa.Column:
    return sa.Column("source_profile", sa.JSON(), nullable=False, server_default="{}")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {column["name"] for column in inspector.get_columns("teachers")}
    with op.batch_alter_table("teachers") as batch:
        for column in _teacher_columns():
            if column.name not in existing:
                batch.add_column(column)
    for table in _PROVENANCE_TABLES:
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "source_profile" in columns:
            continue
        with op.batch_alter_table(table) as batch:
            batch.add_column(_provenance_column())


def downgrade() -> None:
    for table in _PROVENANCE_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("source_profile")
    with op.batch_alter_table("teachers") as batch:
        for column in reversed(_teacher_columns()):
            batch.drop_column(column.name)
