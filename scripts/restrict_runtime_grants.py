"""Post-migration grants: runtime may read but never mutate Alembic history."""
from sqlalchemy import text

from backend.infrastructure.database import engine


def main() -> None:
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Production PostgreSQL is required")
    with engine.begin() as db:
        db.execute(text("REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM scheduler_app"))
    print("Runtime grants finalized")


if __name__ == "__main__":
    main()
