"""Add versioned bell schedules and course priority policies.

Revision ID: 0006_schedule_configuration
Revises: 0005_atomic_event_sequence
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0006_schedule_configuration"
down_revision = "0005_atomic_event_sequence"
branch_labels = None
depends_on = None


DEFAULT_TIERS = [
    {"code": "A", "name": "A类课程", "rank": 1, "weight": 8, "color": "#4f5bd5"},
    {"code": "B", "name": "B类课程", "rank": 2, "weight": 4, "color": "#477ca8"},
    {"code": "C", "name": "C类课程", "rank": 3, "weight": 2, "color": "#5f8d79"},
    {"code": "D", "name": "D类课程", "rank": 4, "weight": 1, "color": "#8a7d66"},
]


def _id() -> str:
    return str(uuid.uuid4())


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    # Older development builds used metadata.create_all() against persistent
    # databases. That can create the two new tables without adding columns to
    # existing tables or advancing Alembic. Accept that recoverable half-migrated
    # state instead of failing with "table already exists".
    if "schedule_configs" not in existing_tables:
        op.create_table(
            "schedule_configs",
            sa.Column("term_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("state", sa.String(24), nullable=False, server_default="draft"),
            sa.Column("definition", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("published_by", sa.String(36), nullable=True),
            sa.Column("created_by", sa.String(36), nullable=False),
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("school_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
            sa.ForeignKeyConstraint(["published_by"], ["users.id"]),
            sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["term_id"], ["terms.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "term_id", "version", name="uq_schedule_config_term_version"
            ),
        )
        op.create_index(
            "ix_schedule_configs_school_id", "schedule_configs", ["school_id"]
        )
        op.create_index("ix_schedule_configs_term_id", "schedule_configs", ["term_id"])
        op.create_index("ix_schedule_configs_state", "schedule_configs", ["state"])

    if "course_priority_schemes" not in existing_tables:
        op.create_table(
            "course_priority_schemes",
            sa.Column("tiers", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("school_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("school_id"),
        )
        op.create_index(
            "ix_course_priority_schemes_school_id",
            "course_priority_schemes",
            ["school_id"],
        )

    naming_convention = {
        "uq": "uq_%(table_name)s_%(column_0_name)s_%(column_1_name)s"
    }
    period_columns = {item["name"] for item in sa.inspect(bind).get_columns("periods")}
    if "schedule_config_id" not in period_columns:
        with op.batch_alter_table(
            "periods", naming_convention=naming_convention
        ) as batch:
            # PostgreSQL assigns a different name to the original unnamed constraint.
            # SQLite reflection needs the batch naming convention for unnamed uniques.
            uniques = sa.inspect(bind).get_unique_constraints("periods")
            legacy_unique = next(
                item for item in uniques if item["column_names"] == ["term_id", "sequence"]
            )
            batch.drop_constraint(
                legacy_unique["name"] or "uq_periods_term_id_sequence", type_="unique"
            )
            batch.add_column(sa.Column("schedule_config_id", sa.String(36), nullable=True))
            batch.add_column(
                sa.Column(
                    "profile_key",
                    sa.String(64),
                    nullable=False,
                    server_default="legacy",
                )
            )
            batch.add_column(
                sa.Column("block_key", sa.String(64), nullable=False, server_default="")
            )
            batch.add_column(
                sa.Column("kind", sa.String(24), nullable=False, server_default="lesson")
            )
            batch.add_column(
                sa.Column(
                    "duration_minutes",
                    sa.Integer(),
                    nullable=False,
                    server_default="40",
                )
            )
            batch.add_column(
                sa.Column(
                    "schedulable",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.true(),
                )
            )
            batch.add_column(
                sa.Column(
                    "start_mode",
                    sa.String(24),
                    nullable=False,
                    server_default="any",
                )
            )
            batch.add_column(
                sa.Column(
                    "can_chain_next",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.true(),
                )
            )
            batch.create_foreign_key(
                "fk_periods_schedule_config_id",
                "schedule_configs",
                ["schedule_config_id"],
                ["id"],
                ondelete="RESTRICT",
            )
            batch.create_unique_constraint(
                "uq_period_config_profile_sequence",
                ["schedule_config_id", "profile_key", "sequence"],
            )
            batch.create_index("ix_periods_schedule_config_id", ["schedule_config_id"])

    subject_columns = {item["name"] for item in sa.inspect(bind).get_columns("subjects")}
    if "importance_tier" not in subject_columns:
        with op.batch_alter_table("subjects") as batch:
            batch.add_column(
                sa.Column(
                    "importance_tier",
                    sa.String(24),
                    nullable=False,
                    server_default="C",
                )
            )
            batch.add_column(
                sa.Column(
                    "time_preferences",
                    sa.JSON(),
                    nullable=False,
                    server_default="{}",
                )
            )
    requirement_columns = {
        item["name"] for item in sa.inspect(bind).get_columns("course_requirements")
    }
    if "importance_tier" not in requirement_columns:
        with op.batch_alter_table("course_requirements") as batch:
            batch.add_column(sa.Column("importance_tier", sa.String(24), nullable=True))
            batch.add_column(
                sa.Column(
                    "time_preferences",
                    sa.JSON(),
                    nullable=False,
                    server_default="{}",
                )
            )

    now = datetime.now(UTC)
    schools = bind.execute(sa.text("SELECT id FROM schools")).mappings().all()
    for school in schools:
        existing_scheme = bind.execute(
            sa.text(
                "SELECT id FROM course_priority_schemes WHERE school_id=:school_id"
            ),
            {"school_id": school["id"]},
        ).scalar()
        if existing_scheme is None:
            bind.execute(
                sa.text(
                    "INSERT INTO course_priority_schemes "
                    "(id, school_id, tiers, revision, created_at, updated_at) "
                    "VALUES (:id, :school_id, :tiers, 1, :now, :now)"
                ),
                {
                    "id": _id(),
                    "school_id": school["id"],
                    "tiers": json.dumps(DEFAULT_TIERS, ensure_ascii=False),
                    "now": now,
                },
            )
    terms = bind.execute(
        sa.text("SELECT id, school_id, teaching_days FROM terms")
    ).mappings().all()
    for term in terms:
        user_id = bind.execute(
            sa.text(
                "SELECT id FROM users WHERE school_id = :school_id "
                "ORDER BY created_at LIMIT 1"
            ),
            {"school_id": term["school_id"]},
        ).scalar_one()
        periods = bind.execute(
            sa.text(
                "SELECT id, sequence, name, starts_at, ends_at, segment "
                "FROM periods WHERE term_id = :term_id ORDER BY sequence"
            ),
            {"term_id": term["id"]},
        ).mappings().all()
        teaching_days = term["teaching_days"]
        if isinstance(teaching_days, str):
            teaching_days = json.loads(teaching_days)
        blocks = []
        for period in periods:
            blocks.append(
                {
                    "key": f"p{period['sequence']}",
                    "name": period["name"],
                    "kind": "lesson",
                    "starts_at": period["starts_at"],
                    "duration_minutes": 40,
                    "segment": period["segment"],
                    "schedulable": True,
                    "start_mode": "any",
                    "can_chain_next": True,
                }
            )
        definition = {
            "profiles": [{"key": "legacy", "name": "原有作息", "blocks": blocks}],
            "assignments": [
                {"day": day, "profile_key": "legacy", "enabled": True}
                for day in teaching_days
            ],
            "time_bands": [],
        }
        config_id = bind.execute(
            sa.text(
                "SELECT id FROM schedule_configs "
                "WHERE term_id=:term_id AND state='published' "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"term_id": term["id"]},
        ).scalar()
        if config_id is None:
            config_id = _id()
            next_version = (
                bind.execute(
                    sa.text(
                        "SELECT COALESCE(MAX(version), 0) + 1 FROM schedule_configs "
                        "WHERE term_id=:term_id"
                    ),
                    {"term_id": term["id"]},
                ).scalar()
                or 1
            )
            bind.execute(
                sa.text(
                    "INSERT INTO schedule_configs "
                    "(id, school_id, term_id, name, version, state, definition, "
                    "published_at, published_by, created_by, revision, created_at, updated_at) "
                    "VALUES (:id, :school_id, :term_id, :name, :version, 'published', "
                    ":definition, :now, :user_id, :user_id, 1, :now, :now)"
                ),
                {
                    "id": config_id,
                    "school_id": term["school_id"],
                    "term_id": term["id"],
                    "name": "迁移后的原有作息",
                    "version": next_version,
                    "definition": json.dumps(definition, ensure_ascii=False),
                    "now": now,
                    "user_id": user_id,
                },
            )
        for period in periods:
            bind.execute(
                sa.text(
                    "UPDATE periods SET schedule_config_id=:config_id, "
                    "profile_key='legacy', block_key=:block_key "
                    "WHERE id=:period_id"
                ),
                {
                    "config_id": config_id,
                    "block_key": f"p{period['sequence']}",
                    "period_id": period["id"],
                },
            )

    if bind.dialect.name == "postgresql":
        for table in ("schedule_configs", "course_priority_schemes"):
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY "{table}_school_isolation" ON "{table}" '
                "USING (school_id::text = current_setting('app.school_id', true)) "
                "WITH CHECK (school_id::text = current_setting('app.school_id', true))"
            )


def downgrade() -> None:
    raise RuntimeError("0006_schedule_configuration is intentionally irreversible")
