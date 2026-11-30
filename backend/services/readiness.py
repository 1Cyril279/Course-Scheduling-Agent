"""Dependency readiness with bounded network timeouts; no internal details in HTTP."""

from __future__ import annotations

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from backend.infrastructure.database import SessionLocal
from backend.shared.config import get_settings


def check_dependencies() -> dict[str, bool]:
    settings = get_settings()
    checks: dict[str, bool] = {}
    try:
        with SessionLocal() as db:
            if db.bind and db.bind.dialect.name == "postgresql":
                db.execute(text("SET LOCAL statement_timeout = '3s'"))
            db.execute(text("SELECT 1"))
            checks["database"] = True
            if settings.app_env == "test":
                checks["migrations"] = True
            else:
                head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
                checks["migrations"] = (
                    db.scalar(text("SELECT version_num FROM alembic_version")) == head
                )
            if settings.is_production and db.bind and db.bind.dialect.name == "postgresql":
                checks["database_role"] = not bool(
                    db.scalar(
                        text(
                            "SELECT rolsuper OR rolbypassrls FROM pg_roles "
                            "WHERE rolname=current_user"
                        )
                    )
                )
    except Exception:
        checks["database"] = False
    if settings.use_celery:
        try:
            from redis import Redis

            client = Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
            checks["queue"] = bool(client.ping())
            client.close()
        except Exception:
            checks["queue"] = False
    if settings.object_storage_driver == "s3":
        try:
            import boto3
            from botocore.config import Config as BotoConfig

            client = boto3.client(
                "s3",
                endpoint_url=settings.object_storage_endpoint,
                aws_access_key_id=settings.object_storage_access_key,
                aws_secret_access_key=settings.object_storage_secret_key,
                config=BotoConfig(connect_timeout=3, read_timeout=3, retries={"max_attempts": 0}),
            )
            client.head_bucket(Bucket=settings.object_storage_bucket)
            checks["storage"] = True
        except Exception:
            checks["storage"] = False
    return checks
