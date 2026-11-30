from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import IdempotencyRecord, User
from backend.shared.errors import DomainError


def request_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def begin_idempotent_operation(
    db: Session,
    *,
    school_id: str,
    actor_id: str,
    operation: str,
    idempotency_key: str,
    payload: dict[str, Any],
    resource_type: str,
) -> tuple[IdempotencyRecord, bool]:
    # Serializing requests from the same actor closes the check-then-insert race
    # without coupling business tables to HTTP idempotency semantics.
    db.scalar(select(User.id).where(User.id == actor_id).with_for_update())
    digest = request_hash(payload)
    existing = db.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.school_id == school_id,
            IdempotencyRecord.actor_id == actor_id,
            IdempotencyRecord.operation == operation,
            IdempotencyRecord.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise DomainError(
                "idempotency.key_reused",
                "同一幂等键不能用于不同请求",
                status=409,
            )
        return existing, False
    record = IdempotencyRecord(
        school_id=school_id,
        actor_id=actor_id,
        operation=operation,
        idempotency_key=idempotency_key,
        request_hash=digest,
        resource_type=resource_type,
        status="pending",
    )
    db.add(record)
    db.flush()
    return record, True


def complete_idempotent_operation(
    record: IdempotencyRecord,
    resource_id: str,
) -> None:
    record.resource_id = resource_id
    record.status = "completed"
