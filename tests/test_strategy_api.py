from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import RuleRecord, ScheduleVersion, User
from tests.test_workbench_api import _create_completed_version
from tests.test_workbench_api import admin_client as admin_client


def test_strategy_decision_is_idempotent_and_rejects_stale_or_reused_answers(admin_client):
    client, csrf = admin_client
    version = _create_completed_version(client, csrf)
    url = f"/api/v1/schedule-versions/{version['id']}"
    with SessionLocal() as db:
        entity = db.get(ScheduleVersion, version["id"])
        actor = db.scalar(select(User).where(User.role == "system_admin"))
        rule = RuleRecord(
            school_id=entity.school_id,
            term_id=entity.term_id,
            rule_type="slot_preference",
            scope={"type": "all"},
            hardness="soft",
            parameters={"slots": ["0:1"]},
            weight_level=3,
            created_by=actor.id,
            updated_by=actor.id,
        )
        db.add(rule)
        db.commit()
        rule_id = rule.id
    try:
        report = client.post(url + "/validate", headers={"X-CSRF-Token": csrf}).json()
        assert report["soft_violations"] and report["strategy_review"]["status"] == "pending"
        revision = client.get(url).json()["revision"]
        body = {
            "expected_revision": revision,
            "validation_digest": report["strategy_review"]["validation_digest"],
            "decision": "accept",
        }
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}
        accepted = client.post(url + "/strategy-decisions", json=body, headers=headers)
        assert accepted.status_code == 200, accepted.text
        duplicate = client.post(url + "/strategy-decisions", json=body, headers=headers)
        assert duplicate.status_code == 200 and duplicate.json() == accepted.json()
        changed = client.post(
            url + "/strategy-decisions", json={**body, "decision": "manual"}, headers=headers
        )
        assert changed.status_code == 409 and changed.json()["code"] == "idempotency.key_reused"
        stale = client.post(
            url + "/strategy-decisions",
            json=body,
            headers={**headers, "Idempotency-Key": str(uuid4())},
        )
        assert stale.status_code == 409 and stale.json()["code"] == "schedule.strategy_stale"
    finally:
        with SessionLocal() as db:
            db.delete(db.get(RuleRecord, rule_id))
            db.commit()
