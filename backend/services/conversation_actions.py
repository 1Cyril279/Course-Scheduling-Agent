"""Natural-language timetable commands with rollback-only previews."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    AIConversionJob,
    CourseRequirement,
    Period,
    RuleRecord,
    ScheduleCommand,
    ScheduleEntry,
    ScheduleJob,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    Subject,
    Teacher,
    TeachingClass,
)
from backend.services.dialogue import digest
from backend.services.timetable import apply_command, publish_version, validate_version
from backend.shared.errors import DomainError
from backend.shared.ids import new_id


def action_context(db: Session, job: AIConversionJob) -> dict[str, Any]:
    from backend.services.ai_access import ai_job_actor

    actor = ai_job_actor(db, job)
    scheduling = db.get(ScheduleJob, job.schedule_job_id)
    version_id = (job.compiled_plan or {}).get("active_version_id") or (
        scheduling.result_version_id if scheduling else None
    )
    version = db.get(ScheduleVersion, version_id)
    if version is None or version.school_id != job.school_id:
        raise DomainError("ai.version_missing", "尚未生成可操作的课表")
    entries = list(
        db.scalars(
            select(ScheduleEntry).where(
                ScheduleEntry.version_id == version.id, ScheduleEntry.school_id == job.school_id
            )
        )
    )
    if actor.role == "grade_scheduler":
        for entry in entries:
            model = AdminClass if entry.target_type == "admin_class" else TeachingClass
            target = db.get(model, entry.target_id)
            if target is None or getattr(target, "grade", None) not in actor.grade_scope:
                raise DomainError(
                    "auth.grade_forbidden", "AI 操作上下文包含权限范围外课程", status=403
                )
    classes = {
        c.id: c.name
        for c in db.scalars(select(AdminClass).where(AdminClass.school_id == job.school_id))
    }
    classes.update(
        {
            c.id: c.name
            for c in db.scalars(
                select(TeachingClass).where(
                    TeachingClass.school_id == job.school_id, TeachingClass.term_id == job.term_id
                )
            )
        }
    )
    teachers = {
        t.id: t.name for t in db.scalars(select(Teacher).where(Teacher.school_id == job.school_id))
    }
    subjects = {
        s.id: s.name for s in db.scalars(select(Subject).where(Subject.school_id == job.school_id))
    }
    requirements = {
        r.id: r
        for r in db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == job.school_id,
                CourseRequirement.term_id == job.term_id,
            )
        )
    }
    periods = list(
        db.scalars(
            select(Period).where(Period.school_id == job.school_id, Period.term_id == job.term_id)
        )
    )
    commands = list(
        db.scalars(
            select(ScheduleCommand)
            .where(
                ScheduleCommand.school_id == job.school_id, ScheduleCommand.version_id == version.id
            )
            .order_by(ScheduleCommand.created_at.desc())
            .limit(5)
        )
    )
    snapshot = db.get(ScheduleSnapshot, version.snapshot_id) if version.snapshot_id else None
    return {
        "version_id": version.id,
        "revision": version.revision,
        "state": version.state,
        "entries": [
            {
                "id": e.id,
                "class": classes.get(e.target_id, e.target_id),
                "teacher": teachers.get(e.teacher_id),
                "subject": subjects.get(requirements[e.requirement_id].subject_id)
                if e.requirement_id in requirements
                else None,
                "day": e.day,
                "period_id": e.period_id,
                "locked": e.locked,
                "manual_fields": (e.notes or {}).get("manual_fields", []),
                "walking_group_id": e.walking_group_id,
            }
            for e in entries
        ],
        "periods": [
            {"id": p.id, "name": p.name, "sequence": p.sequence, "profile_key": p.profile_key}
            for p in periods
        ],
        "commands": [{"id": c.id, "type": c.command_type} for c in commands],
        "course_preferences": [
            {
                "requirement_id": row["id"],
                "class": classes.get(row["target_id"]),
                "time_preferences": row.get("time_preferences", {}),
            }
            for row in (snapshot.payload.get("requirements", []) if snapshot else [])
        ],
        "time_bands": sorted(
            {
                str(key)
                for slot in (snapshot.payload.get("slots", []) if snapshot else [])
                for key in slot.get("time_band_ids", [])
            }
        ),
        "soft_rules": [
            {
                "rule_id": row["id"],
                "rule_type": row["rule_type"],
                "parameters": row["parameters"],
                "scope": row["scope"],
            }
            for row in (snapshot.payload.get("rules", []) if snapshot else [])
            if row["hardness"] == "soft"
        ],
    }


def action_schema() -> dict[str, Any]:
    properties: dict[str, Any] = {
        "action": {"enum": ["explain", "move", "swap", "undo", "publish", "clarify", "replan"]},
        "question": {"type": ["string", "null"]},
        "entry_id": {"type": ["string", "null"]},
        "swap_entry_id": {"type": ["string", "null"]},
        "day": {"type": ["integer", "null"], "minimum": 0, "maximum": 6},
        "period_id": {"type": ["string", "null"]},
        "command_id": {"type": ["string", "null"]},
        "effective_from": {"type": ["string", "null"]},
        "effective_to": {"type": ["string", "null"]},
        "preference_changes": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "properties": {
                "courses": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "requirement_id": {"type": "string"},
                            "time_preferences": {"type": "object"},
                        },
                        "required": ["requirement_id", "time_preferences"],
                    },
                },
                "rules": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "rule_id": {"type": "string"},
                            "enabled": {"type": "boolean"},
                            "parameters": {"type": "object"},
                        },
                        "required": ["rule_id", "enabled", "parameters"],
                    },
                },
            },
            "required": ["courses", "rules"],
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


def fork_version(
    db: Session, version: ScheduleVersion, actor_id: str
) -> tuple[ScheduleVersion, dict[str, str]]:
    fork = ScheduleVersion(
        school_id=version.school_id,
        term_id=version.term_id,
        parent_version_id=version.id,
        snapshot_id=version.snapshot_id,
        name=version.name + " · 调整草稿",
        state="draft",
        created_by=actor_id,
        quality_score=version.quality_score,
        incomplete_reasons=[],
        effective_from=version.effective_from,
        effective_to=version.effective_to,
    )
    db.add(fork)
    db.flush()
    mapping = {}
    for entry in list(
        db.scalars(select(ScheduleEntry).where(ScheduleEntry.version_id == version.id))
    ):
        values = {
            c.name: getattr(entry, c.name)
            for c in ScheduleEntry.__table__.columns
            if c.name not in {"id", "created_at", "updated_at", "revision", "version_id"}
        }
        copied = ScheduleEntry(version_id=fork.id, **values)
        db.add(copied)
        db.flush()
        mapping[entry.id] = copied.id
    return fork, mapping


def execute_action(
    db: Session, job: AIConversionJob, action: dict[str, Any], actor_id: str
) -> dict[str, Any]:
    context = action_context(db, job)
    if (
        digest(context) != action["context_digest"]
        or context["revision"] != action["version_revision"]
        or context["version_id"] != action["version_id"]
    ):
        raise DomainError("ai.action_stale", "课表发生变化，请重新预览", status=409)
    version = db.get(ScheduleVersion, context["version_id"])
    assert version is not None
    kind = action["action"]
    payload = dict(action["payload"])
    if kind == "replan":
        from backend.services.audit import enqueue_outbox
        from backend.services.scheduling import add_job_event, create_snapshot

        mode = payload.get("preservation_mode")
        if mode not in {"manual_and_locked", "locked_only", "none"}:
            raise DomainError("ai.preservation_required", "请先选择人工安排保留范围", status=409)
        targets = {entry["class"] for entry in context["entries"]}
        grades = set(
            db.scalars(
                select(AdminClass.grade).where(
                    AdminClass.school_id == job.school_id,
                    AdminClass.term_id == job.term_id,
                    AdminClass.name.in_(targets),
                )
            )
        )
        grades.update(
            db.scalars(
                select(TeachingClass.grade).where(
                    TeachingClass.school_id == job.school_id,
                    TeachingClass.term_id == job.term_id,
                    TeachingClass.name.in_(targets),
                )
            )
        )
        plan = SchedulePlan(
            school_id=job.school_id,
            term_id=job.term_id,
            name="AI 重新排课",
            scope={
                "type": "class",
                "class_names": sorted(targets),
                "grades": sorted(grades),
                "preference_changes": payload.get("preference_changes") or {},
            },
            profile="balanced",
            base_version_id=version.id,
            base_revision=version.revision,
            preservation_mode=mode,
            preserve_locked=True,
            created_by=actor_id,
            effective_from=version.effective_from,
            effective_to=version.effective_to,
        )
        db.add(plan)
        db.flush()
        snapshot = create_snapshot(db, plan)
        scheduling = ScheduleJob(
            school_id=job.school_id, plan_id=plan.id, snapshot_id=snapshot.id, created_by=actor_id
        )
        db.add(scheduling)
        db.flush()
        add_job_event(db, scheduling, "job.created", {"stage": "正在按所选保留范围重新排课"})
        outbox = enqueue_outbox(
            db,
            school_id=job.school_id,
            topic="schedule.run",
            aggregate_id=scheduling.id,
            payload={"job_id": scheduling.id, "source": "ai_replan"},
        )
        job.schedule_plan_id, job.schedule_job_id = plan.id, scheduling.id
        job.status, job.stage = "scheduling", "正在重新生成草稿课表"
        return {
            "version_id": version.id,
            "published": False,
            "schedule_job_id": scheduling.id,
            "outbox_id": outbox.id,
        }
    if kind == "publish":
        published = publish_version(
            db,
            school_id=job.school_id,
            version_id=version.id,
            actor_id=actor_id,
            name=version.name,
            effective_from=date.fromisoformat(payload["effective_from"]),
            effective_to=date.fromisoformat(payload["effective_to"]),
            expected_revision=version.revision,
        )
        return {"version_id": published.id, "published": True}
    if version.state == "published":
        if kind == "undo":
            raise DomainError("ai.undo_published", "已发布版本不能直接撤销，请提出新的调课请求")
        version, mapping = fork_version(db, version, actor_id)
        for key in ("entry_id", "swap_entry_id"):
            if payload.get(key):
                payload[key] = mapping.get(payload[key], payload[key])
    types = {"move": "MoveSession", "swap": "SwapSessions", "undo": "Undo"}
    changed, command = apply_command(
        db,
        school_id=job.school_id,
        version_id=version.id,
        actor_id=actor_id,
        command_type=types[kind],
        expected_revision=version.revision,
        payload=payload,
        idempotency_key=new_id(),
        source="ai",
    )
    return {"version_id": changed.id, "command_id": command.id, "published": False}


def prepare_action(
    db: Session, job: AIConversionJob, candidate: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    context = action_context(db, job)
    kind = candidate["action"]
    if kind == "clarify":
        return {}, str(candidate.get("question") or "请说明需要调整的班级、课程和目标时间。")
    if kind == "explain":
        report = validate_version(db, job.school_id, context["version_id"])
        return (
            {},
            f"课表共有{report['entry_count']}次课，硬冲突{report['hard_conflicts']}项，软偏好未满足{report['soft_violations']}项。\\n"
            + json.dumps(report["issues"], ensure_ascii=False),
        )
    if kind == "replan":
        manual_count = sum(bool(entry["manual_fields"]) for entry in context["entries"])
        locked_count = sum(entry["locked"] for entry in context["entries"])
        changes = candidate.get("preference_changes") or {}
        if changes:
            import copy

            from backend.services.preference_overrides import (
                apply_preference_overrides,
                override_rules,
            )

            version = db.get(ScheduleVersion, context["version_id"])
            snapshot = db.get(ScheduleSnapshot, version.snapshot_id) if version else None
            if snapshot is None:
                raise DomainError("ai.preference_missing", "课表缺少偏好快照，请先核对排课资料")
            preview_plan = SchedulePlan(
                school_id=job.school_id,
                term_id=job.term_id,
                base_version_id=context["version_id"],
                scope={"preference_changes": changes},
            )
            rules = list(
                db.scalars(
                    select(RuleRecord).where(
                        RuleRecord.school_id == job.school_id,
                        RuleRecord.term_id == job.term_id,
                        RuleRecord.enabled.is_(True),
                    )
                )
            )
            override_rules(db, preview_plan, rules)
            apply_preference_overrides(db, preview_plan, copy.deepcopy(snapshot.payload))
        preference_details = (
            "；偏好修改：" + json.dumps(changes, ensure_ascii=False) if changes else ""
        )
        return (
            {
                "id": new_id(),
                "action": "replan",
                "payload": {"preference_changes": changes},
                "preservation_required": True,
                "summary": (
                    f"重新安排当前课表 {len(context['entries'])} 次课，"
                    f"其中人工调整 {manual_count} 次、显式锁定 {locked_count} 次。"
                    + preference_details
                ),
                "version_id": context["version_id"],
                "version_revision": context["revision"],
                "context_digest": digest(context),
            },
            "请选择保留全部人工安排、仅显式锁定课程或全量重排，确认后生成新草稿。",
        )
    payload = {
        k: candidate[k]
        for k in (
            "entry_id",
            "swap_entry_id",
            "day",
            "period_id",
            "command_id",
            "effective_from",
            "effective_to",
        )
        if candidate.get(k) is not None
    }
    required = {
        "move": ("entry_id", "day", "period_id"),
        "swap": ("entry_id", "swap_entry_id"),
        "undo": ("command_id",),
        "publish": ("effective_from", "effective_to"),
    }[kind]
    if any(key not in payload for key in required):
        return {}, "请补充操作对象、目标时间；发布需要明确生效开始与结束日期。"
    allowed_entries = {e["id"] for e in context["entries"]}
    if any(
        payload[k] not in allowed_entries for k in ("entry_id", "swap_entry_id") if k in payload
    ):
        raise DomainError("ai.action_reference", "请求中的课程不属于当前课表")
    names = {"move": "移动课程", "swap": "交换课程", "undo": "撤销修改", "publish": "发布课表"}
    labels = {
        e["id"]: f"{e['class']} · {e['subject']} · {e['teacher']}" for e in context["entries"]
    }
    details = [labels[payload[key]] for key in ("entry_id", "swap_entry_id") if key in payload]
    if kind == "move":
        period_name = next(
            (p["name"] for p in context["periods"] if p["id"] == payload["period_id"]), "未知节次"
        )
        details.append(f"目标：周{'一二三四五六日'[payload['day']]} {period_name}")
    if kind == "publish":
        details.append(f"生效日期：{payload['effective_from']} 至 {payload['effective_to']}")
    action = {
        "summary": "；".join([names[kind], *details]),
        "id": new_id(),
        "action": kind,
        "payload": payload,
        "version_id": context["version_id"],
        "version_revision": context["revision"],
        "context_digest": digest(context),
    }
    transaction = db.begin_nested()
    try:
        result = execute_action(db, job, action, job.created_by)
        report = validate_version(db, job.school_id, result["version_id"])
        if report["hard_conflicts"]:
            raise DomainError(
                "ai.action_conflict", "调整产生硬冲突", related_entities=report["issues"]
            )
        action["validation"] = report
        action["before"] = [
            e
            for e in context["entries"]
            if e["id"] in {payload.get("entry_id"), payload.get("swap_entry_id")}
        ]
        action["after"] = payload
    finally:
        transaction.rollback()
    return action, "预览已通过完整校验。请核对操作及影响范围，确认后执行。"
