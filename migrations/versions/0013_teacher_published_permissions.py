"""Teacher published timetable viewing and own-only export permissions."""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0013_teacher_published_permissions"
down_revision = "0012_account_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    roles = sa.table(
        "account_roles",
        sa.column("id"),
        sa.column("permissions", sa.JSON()),
        sa.column("revision"),
        sa.column("base_role"),
        sa.column("built_in"),
    )
    # Migration runs with the migration role; explicitly set each school for FORCE RLS.
    for school_id in bind.execute(sa.text("SELECT id FROM schools")).scalars():
        if bind.dialect.name == "postgresql":
            bind.execute(
                sa.text("SELECT set_config('app.school_id', :id, true)"), {"id": school_id}
            )
        for role_id in bind.execute(
            sa.text(
                "SELECT id FROM account_roles WHERE school_id=:id AND base_role='teacher' AND built_in=true"
            ),
            {"id": school_id},
        ).scalars():
            bind.execute(
                roles.update()
                .where(roles.c.id == role_id)
                .values(
                    permissions=[
                        "report.export.own",
                        "schedule.view.own",
                        "schedule.view.published",
                    ],
                    revision=roles.c.revision + 1,
                )
            )
        bind.execute(
            sa.text(
                "UPDATE user_sessions SET revoked_at=:now WHERE revoked_at IS NULL AND user_id IN (SELECT id FROM users WHERE school_id=:id AND role='teacher')"
            ),
            {"id": school_id, "now": datetime.now(UTC)},
        )


def downgrade() -> None:
    raise RuntimeError("Teacher permission migrations require an explicit reviewed rollback")
