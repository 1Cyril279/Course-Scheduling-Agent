"""Actual runtime-role PostgreSQL checks; probe transaction always rolls back."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend.shared.config import get_settings
from backend.shared.ids import new_id


def main() -> int:
    engine = create_engine(get_settings().database_url, pool_size=1, max_overflow=0)
    if engine.dialect.name != "postgresql":
        raise RuntimeError("A migrated PostgreSQL application connection is required")
    schools = (new_id(), new_id())
    now = datetime.now(UTC)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            if connection.scalar(
                text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")
            ):
                raise RuntimeError("Use the application's NOSUPERUSER NOBYPASSRLS role")
            for school in schools:
                connection.execute(
                    text(
                        "INSERT INTO schools(id,name,timezone,created_at,updated_at) "
                        "VALUES(:id,'RLS probe','Asia/Shanghai',:now,:now)"
                    ),
                    {"id": school, "now": now},
                )
                connection.execute(
                    text("SELECT set_config('app.school_id', :id, true)"), {"id": school}
                )
                connection.execute(
                    text(
                        "INSERT INTO rooms(id,school_id,name,room_type,capacity,"
                        "unavailable_slots,allows_walking,created_at,updated_at,revision) "
                        "VALUES(:id,:school,'RLS probe','普通教室',40,CAST('[]' AS JSON),"
                        "true,:now,:now,1)"
                    ),
                    {"id": new_id(), "school": school, "now": now},
                )
            connection.execute(
                text("SELECT set_config('app.school_id', :id, true)"), {"id": schools[0]}
            )
            assert list(connection.scalars(text("SELECT school_id FROM rooms"))) == [schools[0]]
            assert not connection.execute(
                text("UPDATE rooms SET name='cross-school' WHERE school_id=:id RETURNING id"),
                {"id": schools[1]},
            ).all()
            try:
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "INSERT INTO rooms(id,school_id,name,room_type,capacity,"
                            "unavailable_slots,allows_walking,created_at,updated_at,revision) "
                            "VALUES(:id,:school,'cross-school','普通教室',40,"
                            "CAST('[]' AS JSON),"
                            "true,:now,:now,1)"
                        ),
                        {"id": new_id(), "school": schools[1], "now": now},
                    )
            except DBAPIError as error:
                assert getattr(error.orig, "sqlstate", None) == "42501"
            else:
                raise RuntimeError("Cross-school insert was allowed")
            connection.execute(text("SELECT set_config('app.school_id', '', true)"))
            assert connection.scalar(text("SELECT count(*) FROM rooms")) == 0
            try:
                with connection.begin_nested():
                    connection.execute(text("CREATE TABLE public.runtime_ddl_probe(id integer)"))
            except DBAPIError as error:
                assert getattr(error.orig, "sqlstate", None) == "42501"
            else:
                raise RuntimeError("Runtime role unexpectedly has DDL privileges")
        finally:
            transaction.rollback()
    # Return/reuse the same pooled connection: transaction-local context must be gone.
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM rooms")) == 0
    from scripts.verify_account_rls import main as account_probe

    account_probe()
    print("Runtime-role PostgreSQL RLS/DDL/pool isolation verified; all probes rolled back")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
