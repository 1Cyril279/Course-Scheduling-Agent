"""Single-owner durable local outbox consumer. Celery remains the production option."""

from __future__ import annotations

import fcntl
import logging
import threading
from pathlib import Path
from typing import IO

from sqlalchemy import select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import OutboxMessage
from backend.shared.config import get_settings

logger = logging.getLogger("scheduler.local_worker")


class LocalWorker:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lock: IO[str] | None = None

    def start(self) -> None:
        settings = get_settings()
        if settings.use_celery or not settings.local_worker_enabled or settings.app_env == "test":
            return
        root = Path(settings.local_storage_root)
        root.mkdir(parents=True, exist_ok=True)
        self.lock = (root / ".worker.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            self.lock = None
            return
        self.thread = threading.Thread(target=self.run, name="local-outbox", daemon=True)
        self.thread.start()

    def run(self) -> None:
        from backend.services.audit import execute_local_outbox

        while not self.stop_event.is_set():
            try:
                from backend.services.job_execution import recover_jobs
                recover_jobs()
                with SessionLocal() as db:
                    rows = list(
                        db.execute(
                            select(OutboxMessage.id, OutboxMessage.school_id)
                            .where(OutboxMessage.status == "pending", OutboxMessage.attempts < 3)
                            .order_by(OutboxMessage.created_at)
                            .limit(10)
                        )
                    )
                for message_id, school_id in rows:
                    if self.stop_event.is_set():
                        break
                    try:
                        execute_local_outbox(message_id, school_id)
                    except Exception:
                        logger.exception("local_outbox_failed", extra={"message_id": message_id})
            except Exception:
                logger.exception("local_outbox_poll_failed")
            self.stop_event.wait(get_settings().local_worker_poll_seconds)

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)
        # Keep the process lock during an in-flight job; process exit releases it.
        if self.lock and (not self.thread or not self.thread.is_alive()):
            self.lock.close()
            self.lock = None
