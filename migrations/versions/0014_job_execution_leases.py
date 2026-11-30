"""Durable leases for scheduler, AI and export executions; stop old workers first."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_job_execution_leases"
down_revision = "0013_teacher_published_permissions"
branch_labels = None
depends_on = None
TABLES = ("schedule_jobs", "ai_conversion_jobs", "export_jobs")


def upgrade() -> None:
    bind = op.get_bind()
    for name in TABLES:
        columns = {c["name"] for c in sa.inspect(bind).get_columns(name)}
        if "worker_claim" not in columns:
            op.add_column(name, sa.Column("worker_claim", sa.String(36)))
            op.create_index(f"ix_{name}_worker_claim", name, ["worker_claim"])
        for column in (
            sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
            sa.Column("execution_round", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("recovering", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("retryable", sa.Boolean(), nullable=False, server_default=sa.false()),
        ):
            op.add_column(name, column)
        # Iterate tenant contexts for FORCE RLS even when run by the table owner.
        for school_id in bind.execute(sa.text("SELECT id FROM schools")).scalars():
            if bind.dialect.name == "postgresql":
                bind.execute(
                    sa.text("SELECT set_config('app.school_id', :id, true)"), {"id": school_id}
                )
            if name == "ai_conversion_jobs":
                predicate = "worker_claim IS NOT NULL"
            else:
                predicate = "status = 'running'"
            bind.execute(
                sa.text(
                    f"UPDATE {name} SET worker_claim=NULL, lease_expires_at=CURRENT_TIMESTAMP, "
                    "recovering=true WHERE school_id=:id AND " + predicate
                ),
                {"id": school_id},
            )
    if bind.dialect.name == "postgresql":
        # Runtime grant follows the production role setup, if present.
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='scheduler_app'")):
            bind.execute(
                sa.text(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                    "IN SCHEMA public TO scheduler_app"
                )
            )
            bind.execute(
                sa.text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO scheduler_app")
            )


def downgrade() -> None:
    for name in reversed(TABLES):
        for column in (
            "retryable",
            "recovering",
            "attempts",
            "execution_round",
            "heartbeat_at",
            "lease_expires_at",
        ):
            op.drop_column(name, column)
        if name != "ai_conversion_jobs":
            op.drop_index(f"ix_{name}_worker_claim", table_name=name)
            op.drop_column(name, "worker_claim")
