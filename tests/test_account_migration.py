from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path


def test_account_migration_preserves_credentials_scope_and_sessions(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "legacy-accounts.db"
    environment = {**os.environ, "DATABASE_URL": f"sqlite:///{database}"}

    def migrate(revision: str) -> None:
        subprocess.run(
            [str(root / ".venv/bin/alembic"), "upgrade", revision],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

    migrate("0011_collaborative_scheduling")
    now = "2026-09-01 00:00:00"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO schools(id,name,timezone,created_at,updated_at) VALUES(?,?,?,?,?)",
            ("legacy-school", "旧学校", "Asia/Shanghai", now, now),
        )
        connection.execute(
            "INSERT INTO users(id,school_id,username,display_name,password_hash,role,"
            "grade_scope,active,created_at,updated_at,revision) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "legacy-account",
                "legacy-school",
                "legacy",
                "旧账号",
                "preserved-hash",
                "grade_scheduler",
                '["高一"]',
                0,
                now,
                now,
                7,
            ),
        )
        connection.execute(
            "INSERT INTO user_sessions(id,school_id,user_id,token_hash,csrf_token,expires_at,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                "legacy-session",
                "legacy-school",
                "legacy-account",
                "preserved-token-hash",
                "preserved-csrf",
                "2030-01-01 00:00:00",
                now,
                now,
            ),
        )
    migrate("head")
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT password_hash,role,grade_scope,active,revision,must_change_password,"
            "last_login_at,role_id FROM users WHERE id='legacy-account'"
        ).fetchone()
        assert row is not None
        assert row[:7] == ("preserved-hash", "grade_scheduler", '["高一"]', 0, 7, 0, None)
        assert connection.execute(
            "SELECT school_id,base_role,built_in FROM account_roles WHERE id=?", (row[7],)
        ).fetchone() == ("legacy-school", "grade_scheduler", 1)
        assert connection.execute("SELECT count(*) FROM account_roles").fetchone() == (4,)
        assert connection.execute("SELECT token_hash,csrf_token FROM user_sessions").fetchone() == (
            "preserved-token-hash",
            "preserved-csrf",
        )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    migrate("head")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM account_roles").fetchone() == (4,)


def test_teacher_permission_upgrade_preserves_custom_roles_and_password(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "teacher-upgrade.db"
    environment = {**os.environ, "DATABASE_URL": f"sqlite:///{database}"}

    def migrate(revision: str) -> None:
        subprocess.run(
            [str(root / ".venv/bin/alembic"), "upgrade", revision],
            cwd=root,
            env=environment,
            check=True,
            capture_output=True,
        )

    migrate("0012_account_management")
    now = "2026-09-01 00:00:00"
    with sqlite3.connect(database) as db:
        db.execute(
            "INSERT INTO schools(id,name,timezone,created_at,updated_at) VALUES('s',"
            "'学校','Asia/Shanghai',?,?)",
            (now, now),
        )
        for role_id, builtin in [("built", 1), ("custom", 0)]:
            db.execute(
                "INSERT INTO account_roles(id,school_id,name,base_role,permissions,built_in,"
                "created_at,updated_at,revision) VALUES(?,'s',?,'teacher',"
                "'[\"schedule.view.own\"]',?,?,?,1)",
                (role_id, role_id, builtin, now, now),
            )
        db.execute(
            "INSERT INTO users(id,school_id,username,display_name,password_hash,role,"
            "role_id,grade_scope,active,must_change_password,created_at,updated_at,"
            "revision) VALUES('u','s','teacher','老师','original-hash','teacher','built',"
            "'[]',1,0,?,?,4)",
            (now, now),
        )
        db.execute(
            "INSERT INTO user_sessions(id,school_id,user_id,token_hash,csrf_token,"
            "expires_at,created_at,updated_at) VALUES('session','s','u','token','csrf',"
            "'2030-01-01',?,?)",
            (now, now),
        )
    migrate("head")
    with sqlite3.connect(database) as db:
        import json

        permissions = json.loads(
            db.execute("SELECT permissions FROM account_roles WHERE id='built'").fetchone()[0]
        )
        assert set(permissions) == {
            "schedule.view.own",
            "schedule.view.published",
            "report.export.own",
        }
        assert json.loads(
            db.execute("SELECT permissions FROM account_roles WHERE id='custom'").fetchone()[0]
        ) == ["schedule.view.own"]
        assert db.execute(
            "SELECT password_hash,active,must_change_password,revision FROM users WHERE id='u'"
        ).fetchone() == ("original-hash", 1, 0, 4)
        assert (
            db.execute("SELECT revoked_at FROM user_sessions WHERE id='session'").fetchone()[0]
            is not None
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
