from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.shared.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
connect_args = (
    {"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {"connect_timeout": 5}
)
engine: Engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    connect_args=connect_args,
    pool_timeout=5,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(dbapi_connection: Connection, _: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def create_schema() -> None:
    from backend.infrastructure import models  # noqa: F401

    Base.metadata.create_all(engine)


def set_tenant(db: Session, school_id: str) -> None:
    """Keep tenant binding across commits without leaking it through pooled connections."""
    db.info["school_id"] = school_id
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('app.school_id', :school_id, true)"), {"school_id": school_id}
        )


@event.listens_for(Session, "after_begin")
def bind_tenant_transaction(session: Session, transaction: object, connection: Connection) -> None:
    if session.info.get("school_id") and connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT set_config('app.school_id', :school_id, true)"),
            {"school_id": session.info["school_id"]},
        )
