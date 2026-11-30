"""Check account-role isolation on migrated PostgreSQL; all probe data is rolled back."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend.shared.config import get_settings
from backend.shared.ids import new_id


def main() -> int:
    engine = create_engine(get_settings().database_url)
    if engine.dialect.name != "postgresql":
        raise RuntimeError("This check requires a migrated PostgreSQL DATABASE_URL")
    first, second = new_id(), new_id()
    now = datetime.now(UTC)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            # A superuser bypasses FORCE RLS, so fail instead of claiming an isolation pass.
            bypasses = connection.scalar(
                text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            )
            if bypasses:
                raise RuntimeError("Run with the application's non-superuser, non-BYPASSRLS role")
            for school in (first, second):
                connection.execute(
                    text(
                        "INSERT INTO schools(id,name,timezone,created_at,updated_at) "
                        "VALUES(:id,'Account RLS probe','Asia/Shanghai',:now,:now)"
                    ),
                    {"id": school, "now": now},
                )
                connection.execute(
                    text("SELECT set_config('app.school_id', :id, true)"), {"id": school}
                )
                connection.execute(
                    text(
                        "INSERT INTO account_roles(id,school_id,name,base_role,"
                        "permissions,built_in,"
                        "created_at,updated_at,revision) VALUES(:id,:school,'RLS probe','teacher',"
                        "CAST('[]' AS JSON),false,:now,:now,1)"
                    ),
                    {"id": new_id(), "school": school, "now": now},
                )
            for school in (first, second):
                connection.execute(
                    text("SELECT set_config('app.school_id', :id, true)"), {"id": school}
                )
                visible = list(connection.scalars(text("SELECT school_id FROM account_roles")))
                if visible != [school]:
                    raise RuntimeError("Account-role read isolation failed")
            connection.execute(text("SELECT set_config('app.school_id', :id, true)"), {"id": first})
            changed = connection.execute(
                text(
                    "UPDATE account_roles SET name='Cross school' WHERE school_id=:id RETURNING id"
                ),
                {"id": second},
            ).all()
            if changed:
                raise RuntimeError("Account-role update isolation failed")
            try:
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "INSERT INTO account_roles(id,school_id,name,base_role,"
                            "permissions,built_in,"
                            "created_at,updated_at,revision) "
                            "VALUES(:id,:school,'Cross school','teacher',"
                            "CAST('[]' AS JSON),false,:now,:now,1)"
                        ),
                        {"id": new_id(), "school": second, "now": now},
                    )
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) != "42501":
                    raise
            else:
                raise RuntimeError("Account-role cross-school insert was allowed")
            connection.execute(text("SELECT set_config('app.school_id', '', true)"))
            if connection.scalar(text("SELECT count(*) FROM account_roles")) != 0:
                raise RuntimeError("Missing-school context must deny all role reads")
        finally:
            transaction.rollback()
    print("PostgreSQL account-role RLS read/write isolation verified (probe data rolled back)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
