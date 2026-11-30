"""Remove only old unreferenced execution files; completed downloads remain intact."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import ExportJob, School
from backend.shared.config import get_settings


def cleanup_orphan_exports(days: int = 14) -> int:
    if days < 1:
        raise ValueError("retention must be at least one day")
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(days=days)
    active: set[str] = set()
    with SessionLocal() as root_db:
        schools = list(root_db.scalars(select(School.id)))
    for school in schools:
        with SessionLocal() as db:
            set_tenant(db, school)
            active.update(
                str(path)
                for path in db.scalars(
                    select(ExportJob.storage_path).where(ExportJob.storage_path.is_not(None))
                )
            )
    deleted = 0
    if settings.object_storage_driver == "s3":
        from backend.infrastructure.file_storage import S3FileStorage

        storage = S3FileStorage()
        pages = storage.client.get_paginator("list_objects_v2").paginate(
            Bucket=storage.bucket, Prefix="exports/"
        )
        for page in pages:
            for item in page.get("Contents", []):
                if item["Key"] not in active and item["LastModified"] < cutoff:
                    storage.client.delete_object(Bucket=storage.bucket, Key=item["Key"])
                    deleted += 1
    else:
        root = Path(settings.local_storage_root).resolve()
        for path in (root / "exports").rglob("*"):
            if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
                continue
            key = path.relative_to(root).as_posix()
            if key not in active and path.stat().st_mtime < cutoff.timestamp():
                path.unlink()
                deleted += 1
    return deleted
