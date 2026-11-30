from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("metadata_precreated", [False, True])
def test_legacy_periods_are_backfilled_into_published_schedule(
    tmp_path: Path,
    metadata_precreated: bool,
) -> None:
    database = tmp_path / "legacy.db"
    root = Path(__file__).resolve().parents[1]
    environment = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{database}",
    }
    subprocess.run(
        [str(root / ".venv/bin/alembic"), "upgrade", "0005_atomic_event_sequence"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    now = "2026-01-01 00:00:00"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO schools "
            "(id, name, timezone, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            ("school-legacy", "旧学校", "Asia/Shanghai", now, now),
        )
        connection.execute(
            "INSERT INTO users "
            "(id, school_id, username, display_name, password_hash, role, grade_scope, "
            "active, created_at, updated_at, revision) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "user-legacy",
                "school-legacy",
                "legacy",
                "旧管理员",
                "hash",
                "admin",
                "[]",
                1,
                now,
                now,
                1,
            ),
        )
        connection.execute(
            "INSERT INTO terms "
            "(id, school_id, academic_year, semester, starts_on, ends_on, "
            "teaching_days, active, created_at, updated_at, revision) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "term-legacy",
                "school-legacy",
                "2026-2027",
                "秋季",
                "2026-09-01",
                "2027-01-31",
                "[0, 1, 2, 3, 4]",
                1,
                now,
                now,
                1,
            ),
        )
        connection.execute(
            "INSERT INTO periods "
            "(id, school_id, term_id, sequence, name, starts_at, ends_at, segment, "
            "allows_consecutive, created_at, updated_at, revision) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "period-legacy",
                "school-legacy",
                "term-legacy",
                1,
                "第一节",
                "08:00",
                "08:40",
                "morning",
                1,
                now,
                now,
                1,
            ),
        )
        connection.commit()

    if metadata_precreated:
        subprocess.run(
            [
                str(root / ".venv/bin/python"),
                "-c",
                "from backend.infrastructure.database import create_schema; create_schema()",
            ],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

    subprocess.run(
        [str(root / ".venv/bin/alembic"), "upgrade", "head"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )

    with sqlite3.connect(database) as connection:
        config = connection.execute(
            "SELECT id, state, definition FROM schedule_configs WHERE term_id = 'term-legacy'"
        ).fetchone()
        migrated_period = connection.execute(
            "SELECT schedule_config_id, profile_key, block_key "
            "FROM periods WHERE id = 'period-legacy'"
        ).fetchone()
        subject_columns = {row[1] for row in connection.execute("PRAGMA table_info(subjects)")}
        requirement_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(course_requirements)")
        }
    assert config is not None
    assert config[1] == "published"
    assert migrated_period == (config[0], "legacy", "p1")
    assert {"importance_tier", "time_preferences"} <= subject_columns
    assert {"importance_tier", "time_preferences"} <= requirement_columns


def test_collaboration_migration_preserves_published_history(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "collaboration.db"
    environment = {**os.environ, "DATABASE_URL": f"sqlite:///{database}"}
    executable = str(root / ".venv/bin/alembic")
    subprocess.run(
        [executable, "upgrade", "0010_ai_protocol"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO schedule_versions (id, school_id, term_id, name, state, "
            "quality_score, incomplete_reasons, validation_version, validation_report, "
            "created_by, created_at, updated_at, revision, effective_from, effective_to) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "history",
                "school",
                "term",
                "已发布历史",
                "published",
                88,
                "[]",
                1,
                '{"valid": true}',
                "actor",
                "2026-09-01",
                "2026-09-01",
                7,
                "2026-09-01",
                "2027-01-31",
            ),
        )
        before = connection.execute("SELECT * FROM schedule_versions WHERE id='history'").fetchone()
    subprocess.run(
        [executable, "upgrade", "head"],
        cwd=root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    with sqlite3.connect(database) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(schedule_versions)")]
        after = connection.execute("SELECT * FROM schedule_versions WHERE id='history'").fetchone()
        assert after is not None and before is not None
        assert (
            tuple(
                value
                for name, value in zip(columns, after, strict=True)
                if name != "strategy_review"
            )
            == before
        )
        assert after[columns.index("strategy_review")] == "{}"
        plan_columns = {row[1] for row in connection.execute("PRAGMA table_info(schedule_plans)")}
        assert {"preservation_mode", "base_revision"} <= plan_columns
