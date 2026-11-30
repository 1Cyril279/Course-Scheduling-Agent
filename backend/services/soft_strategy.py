"""Version-bound decisions about unmet soft constraints."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AIConversationMessage,
    AIConversionJob,
    ScheduleEntry,
    ScheduleVersion,
)
from backend.shared.errors import DomainError
from backend.shared.ids import new_id


def refresh_strategy_review(
    version: ScheduleVersion, issues: list[dict[str, Any]], entries: list[ScheduleEntry]
) -> dict[str, Any]:
    soft = [item for item in issues if item["level"] != "error"]
    affected = {
        entity["id"]
        for item in soft
        for entity in item.get("related_entities", [])
        if entity.get("type") == "schedule_entry"
    }
    evidence = {
        "issues": sorted(soft, key=lambda item: json.dumps(item, sort_keys=True)),
        "entries": sorted(
            [
                (entry.id, entry.day, entry.period_id, entry.teacher_id, entry.room_id)
                for entry in entries
                if entry.id in affected
            ]
        ),
        "effective_from": str(version.effective_from),
        "effective_to": str(version.effective_to),
    }
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    grouped: dict[tuple[str, tuple[tuple[str, str], ...]], list[dict[str, Any]]] = defaultdict(list)
    for item in soft:
        objects = tuple(
            sorted(
                (entity["type"], entity["id"])
                for entity in item.get("related_entities", [])
                if entity["type"] != "schedule_entry"
            )
        )
        grouped[(item["code"], objects)].append(item)
    groups = []
    for (code, _objects), items in sorted(grouped.items()):
        entities = {
            (entity["type"], entity["id"])
            for item in items
            for entity in item.get("related_entities", [])
        }
        groups.append(
            {
                "code": code,
                "title": items[0]["title"],
                "detail": items[0]["detail"],
                "count": len(items),
                "penalty": sum(int(item.get("penalty", 0)) for item in items),
                "related_entities": [{"type": kind, "id": key} for kind, key in sorted(entities)],
            }
        )
    previous = version.strategy_review or {}
    review = {
        **(previous if previous.get("validation_digest") == digest else {}),
        "status": previous.get("status", "pending")
        if soft and previous.get("validation_digest") == digest
        else "pending"
        if soft
        else "clear",
        "validation_digest": digest,
        "version_revision": version.revision,
        "groups": groups,
        "question": "仍有软性限制未满足，请选择接受当前取舍、修改偏好后重排或转人工处理。"
        if soft
        else "",
    }
    if version.state not in {"published", "retired", "archived"}:
        version.strategy_review = review
    return review


def decide_strategy(
    version: ScheduleVersion,
    *,
    expected_revision: int,
    validation_digest: str,
    decision: str,
    actor_id: str,
) -> dict[str, Any]:
    if version.state not in {"draft", "editing", "incomplete_draft"}:
        raise DomainError("schedule.immutable", "当前课表不可修改", status=409)
    review = version.strategy_review or {}
    if (
        version.revision != expected_revision
        or review.get("validation_digest") != validation_digest
    ):
        raise DomainError(
            "schedule.strategy_stale", "课表或软限制已变化，请重新检查后回答", status=409
        )
    if decision not in {"accept", "manual"}:
        raise DomainError("schedule.strategy_invalid", "请选择有效处理策略")
    version.revision += 1
    version.strategy_review = {
        **review,
        "status": "accepted" if decision == "accept" else "manual",
        "decision": decision,
        "actor_id": actor_id,
        "decided_at": datetime.now(UTC).isoformat(),
        "version_revision": version.revision,
    }
    return version.strategy_review


def attach_soft_question(db: Session, schedule_job_id: str, version: ScheduleVersion) -> None:
    review = version.strategy_review or {}
    if review.get("status") != "pending":
        return
    for session in db.scalars(
        select(AIConversionJob).where(AIConversionJob.schedule_job_id == schedule_job_id)
    ):
        question = {
            "id": review["validation_digest"][:20],
            "code": "schedule.soft_strategy",
            "kind": "soft_strategy",
            "required": True,
            "question": review["question"],
            "reason": "草稿可行，但部分软限制未满足，回答后才能发布。",
            "options": ["接受当前取舍", "修改偏好后重排", "转人工处理"],
            "groups": review["groups"],
            "version_id": version.id,
            "version_revision": version.revision,
            "validation_digest": review["validation_digest"],
        }
        plan = dict(session.compiled_plan or {})
        plan.update(
            {"questions": [question], "soft_strategy": question, "active_version_id": version.id}
        )
        session.compiled_plan, session.current_question = plan, question
        session.status, session.stage = "awaiting_answer", "等待软限制处理策略"
        session.revision += 1
        content = review["question"] + "\n" + json.dumps(review["groups"], ensure_ascii=False)
        db.add(
            AIConversationMessage(
                id=new_id(),
                school_id=session.school_id,
                job_id=session.id,
                role="assistant",
                kind="question",
                content=content,
                content_sha256=hashlib.sha256(content.encode()).hexdigest(),
                metadata_json={"code": "schedule.soft_strategy"},
            )
        )
