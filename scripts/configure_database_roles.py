"""Run using ADMIN_DATABASE_URL on new or existing databases; secrets never printed."""

from __future__ import annotations

import os

import psycopg
from psycopg import sql


def main() -> None:
    admin_url = os.environ["ADMIN_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    passwords = {
        "scheduler_migrator": os.environ["MIGRATOR_DB_PASSWORD"],
        "scheduler_app": os.environ["APP_DB_PASSWORD"],
    }
    if any(len(p) < 24 or p.startswith("replace-") for p in passwords.values()):
        raise ValueError("数据库密码必须是至少24字符的独立随机值")
    with psycopg.connect(admin_url) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")
            if not cursor.fetchone()[0]:
                raise RuntimeError("Role setup requires a database administrator")
            for name, password in passwords.items():
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,))
                if cursor.fetchone() is None:
                    cursor.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(name)))
                cursor.execute(
                    sql.SQL(
                        "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOBYPASSRLS "
                        "NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}"
                    ).format(sql.Identifier(name), sql.Literal(password))
                )
            cursor.execute("SELECT current_database()")
            database = cursor.fetchone()[0]
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO scheduler_app, scheduler_migrator").format(
                    sql.Identifier(database)
                )
            )
            cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cursor.execute("GRANT USAGE, CREATE ON SCHEMA public TO scheduler_migrator")
            cursor.execute("GRANT USAGE ON SCHEMA public TO scheduler_app")
            cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
            tables = cursor.fetchall()
            for (table,) in tables:
                cursor.execute(
                    sql.SQL("ALTER TABLE public.{} OWNER TO scheduler_migrator").format(
                        sql.Identifier(table)
                    )
                )
            cursor.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                "IN SCHEMA public TO scheduler_app"
            )
            cursor.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO scheduler_app")
            cursor.execute(
                "ALTER DEFAULT PRIVILEGES FOR ROLE scheduler_migrator IN SCHEMA public "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO scheduler_app"
            )
            cursor.execute(
                "ALTER DEFAULT PRIVILEGES FOR ROLE scheduler_migrator IN SCHEMA public "
                "GRANT USAGE, SELECT ON SEQUENCES TO scheduler_app"
            )
            # Application must not modify the migration marker.
            if any(table == "alembic_version" for (table,) in tables):
                cursor.execute(
                    "REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM scheduler_app"
                )
    print("Database roles configured; runtime role has no superuser/BYPASSRLS/DDL privileges")


if __name__ == "__main__":
    main()
