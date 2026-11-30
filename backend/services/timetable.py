from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Period,
    Room,
    RuleRecord,
    ScheduleCommand,
    ScheduleEntry,
    SchedulePlan,
    ScheduleSnapshot,
    ScheduleVersion,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
    Term,
)
from backend.modules.academic.domain import EffectiveDateRange
from backend.modules.timetable.domain import ensure_transition
from backend.shared.errors import DomainError


def serialize_entry(entry: ScheduleEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "requirement_id": entry.requirement_id,
        "occurrence": entry.occurrence,
        "day": entry.day,
        "period_id": entry.period_id,
        "teacher_id": entry.teacher_id,
        "target_type": entry.target_type,
        "target_id": entry.target_id,
        "room_id": entry.room_id,
        "walking_group_id": entry.walking_group_id,
        "duration": entry.duration,
        "locked": entry.locked,
        "revision": entry.revision,
        "manual_fields": (entry.notes or {}).get("manual_fields", []),
    }


def version_entries(db: Session, school_id: str, version_id: str) -> list[ScheduleEntry]:
    return list(
        db.scalars(
            select(ScheduleEntry).where(
                ScheduleEntry.school_id == school_id,
                ScheduleEntry.version_id == version_id,
            )
        )
    )


def student_ids_for_entry(db: Session, entry: ScheduleEntry) -> set[str]:
    if entry.target_type == "teaching_class":
        return set(
            db.scalars(
                select(TeachingClassMembership.student_id).where(
                    TeachingClassMembership.teaching_class_id == entry.target_id
                )
            )
        )
    return set(db.scalars(select(Student.id).where(Student.admin_class_id == entry.target_id)))


def affected_entries_for_move(db: Session, entry: ScheduleEntry) -> list[ScheduleEntry]:
    if not entry.walking_group_id:
        return [entry]
    return list(
        db.scalars(
            select(ScheduleEntry).where(
                ScheduleEntry.version_id == entry.version_id,
                ScheduleEntry.walking_group_id == entry.walking_group_id,
                ScheduleEntry.occurrence == entry.occurrence,
            )
        )
    )


def period_coverage(periods: list[Period], period_id: str, duration: int) -> tuple[str, ...]:
    """Return stable period IDs occupied by a session, or an empty tuple if it overruns."""
    start_period = next((period for period in periods if period.id == period_id), None)
    if start_period is None:
        return ()
    if duration == 1 and start_period.start_mode != "any":
        return ()
    if duration > 1 and start_period.start_mode not in {"any", "block_only"}:
        return ()
    by_sequence = {
        period.sequence: period
        for period in periods
        if period.schedule_config_id == start_period.schedule_config_id
        and period.profile_key == start_period.profile_key
    }
    covered: list[str] = []
    for offset in range(duration):
        current = by_sequence.get(start_period.sequence + offset)
        if current is None:
            return ()
        if offset and current.start_mode not in {"any", "continuation"}:
            return ()
        if offset:
            previous = by_sequence[start_period.sequence + offset - 1]
            if not previous.can_chain_next:
                return ()
        covered.append(current.id)
    return tuple(covered)


def preview_move(
    db: Session,
    school_id: str,
    version_id: str,
    entry_id: str,
    day: int,
    period_id: str,
    swap_entry_id: str | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    version = db.scalar(
        select(ScheduleVersion)
        .where(ScheduleVersion.id == version_id, ScheduleVersion.school_id == school_id)
        .with_for_update()
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    # A preview computed against an older revision must never be applied, so the
    # caller can detect that its result went stale before the drop.
    if expected_revision is not None and version.revision != expected_revision:
        raise DomainError(
            "schedule.revision_conflict",
            "课表已被其他操作更新，请刷新后重试",
            status=409,
            detail=f"当前修订为 {version.revision}，预览基于 {expected_revision}。",
        )
    if version.state not in {"editing", "draft", "incomplete_draft"}:
        raise DomainError("schedule.immutable", "当前状态的课表不可修改", status=409)
    entry = db.scalar(
        select(ScheduleEntry).where(
            ScheduleEntry.id == entry_id,
            ScheduleEntry.version_id == version_id,
            ScheduleEntry.school_id == school_id,
        )
    )
    if entry is None:
        raise DomainError("schedule.entry_not_found", "课程安排不存在", status=404)
    period = db.scalar(
        select(Period).where(
            Period.id == period_id,
            Period.term_id == version.term_id,
            Period.school_id == school_id,
        )
    )
    if period is None:
        raise DomainError("schedule.period_not_found", "目标节次不存在", status=404)
    term = db.get(Term, version.term_id)
    if term is None or day not in term.teaching_days:
        raise DomainError("schedule.day_invalid", "目标不是本学期教学日", status=409)
    periods = list(
        db.scalars(
            select(Period)
            .where(
                Period.term_id == version.term_id,
                Period.school_id == school_id,
            )
            .order_by(Period.sequence)
        )
    )
    affected = affected_entries_for_move(db, entry)
    affected_ids = {item.id for item in affected}
    destination = list(
        db.scalars(
            select(ScheduleEntry).where(
                ScheduleEntry.version_id == version_id,
                ScheduleEntry.day == day,
                ScheduleEntry.id.not_in(affected_ids),
            )
        )
    )
    if swap_entry_id:
        destination = [item for item in destination if item.id != swap_entry_id]
    # Courses already in the target slot. Surfaced so the operator chooses which
    # one to swap with instead of the client silently taking the first.
    target_coverage: set[str] = set()
    for moving in affected:
        target_coverage.update(period_coverage(periods, period_id, moving.duration))
    occupants: list[dict[str, Any]] = [
        {
            "entry_id": item.id,
            "teacher_id": item.teacher_id,
            "target_type": item.target_type,
            "target_id": item.target_id,
            "duration": item.duration,
            "locked": item.locked,
        }
        for item in destination
        if target_coverage.intersection(period_coverage(periods, item.period_id, item.duration))
    ]
    requires_swap_choice = len(occupants) > 1 and swap_entry_id is None
    base: dict[str, Any] = {
        "revision": version.revision,
        "occupants": sorted(occupants, key=lambda item: str(item["entry_id"])),
        "requires_swap_choice": requires_swap_choice,
    }
    if any(item.locked for item in affected):
        return {
            **base,
            "level": "hard",
            "title": "已锁定课程不能移动",
            "conflicts": [
                {
                    "level": "error",
                    "code": "entry.locked",
                    "title": "课程已锁定",
                    "detail": "请先解锁课程或同步走班组。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["解锁课程"],
                }
            ],
            "score_delta": -100,
            "affected_entry_ids": sorted(affected_ids),
        }
    conflicts: list[dict[str, Any]] = []
    for moving in affected:
        teacher = db.get(Teacher, moving.teacher_id)
        room = db.get(Room, moving.room_id) if moving.room_id else None
        moving_coverage = period_coverage(periods, period_id, moving.duration)
        if not moving_coverage:
            conflicts.append(
                {
                    "level": "error",
                    "code": "session.duration_overrun",
                    "title": "连堂课程超出当天节次",
                    "detail": f"该课程持续 {moving.duration} 节，目标节次之后没有足够时间。",
                    "related_entities": [{"type": "schedule_entry", "id": moving.id}],
                    "remediation": ["选择更早的节次"],
                }
            )
            continue
        covered_periods = [
            next(item for item in periods if item.id == covered_id)
            for covered_id in moving_coverage
        ]
        covered_keys = {
            key
            for covered_period in covered_periods
            for key in (
                f"{day}:{covered_period.sequence}",
                f"{day}:{covered_period.id}",
            )
        }
        if teacher and covered_keys.intersection(teacher.unavailable_slots):
            conflicts.append(
                {
                    "level": "error",
                    "code": "teacher.unavailable",
                    "title": f"{teacher.name} 在该时段不可排",
                    "detail": "目标时段与教师不可排时间或集体备课冲突。",
                    "related_entities": [{"type": "teacher", "id": teacher.id}],
                    "remediation": ["选择其他时段", "调整教师时间规则"],
                }
            )
        if room and covered_keys.intersection(room.unavailable_slots):
            conflicts.append(
                {
                    "level": "error",
                    "code": "room.unavailable",
                    "title": f"{room.name} 在该时段不可用",
                    "detail": "目标教室存在维修、考试或其他不可用安排。",
                    "related_entities": [{"type": "room", "id": room.id}],
                    "remediation": ["更换教室", "选择其他时段"],
                }
            )
        moving_students = student_ids_for_entry(db, moving)
        for occupied in destination:
            occupied_coverage = period_coverage(periods, occupied.period_id, occupied.duration)
            if not set(moving_coverage).intersection(occupied_coverage):
                continue
            reasons: list[str] = []
            if occupied.teacher_id == moving.teacher_id:
                reasons.append("教师冲突")
            if (
                occupied.target_type == moving.target_type
                and occupied.target_id == moving.target_id
            ):
                reasons.append("班级冲突")
            if occupied.room_id and occupied.room_id == moving.room_id:
                reasons.append("教室冲突")
            if moving_students.intersection(student_ids_for_entry(db, occupied)):
                reasons.append("学生冲突")
            if reasons:
                conflicts.append(
                    {
                        "level": "error",
                        "code": "resource.double_booking",
                        "title": "、".join(reasons),
                        "detail": f"与目标时段课程 {occupied.id} 冲突。",
                        "related_entities": [{"type": "schedule_entry", "id": occupied.id}],
                        "remediation": ["选择其他时段", "使用课程交换"],
                    }
                )
    if conflicts:
        return {
            **base,
            "level": "hard",
            "title": "存在硬冲突，禁止放置",
            "conflicts": conflicts,
            "score_delta": -100,
            "affected_entry_ids": sorted(affected_ids),
        }
    # Validate a temporary complete timetable, then discard every preview mutation.
    transaction = db.begin_nested()
    try:
        baseline = validate_version(db, school_id, version_id)
        origin_day, origin_period = entry.day, entry.period_id
        for moving in affected:
            moving.day, moving.period_id = day, period_id
        if swap_entry_id:
            counterpart = db.scalar(
                select(ScheduleEntry).where(
                    ScheduleEntry.id == swap_entry_id,
                    ScheduleEntry.version_id == version_id,
                    ScheduleEntry.school_id == school_id,
                )
            )
            if counterpart is None:
                raise DomainError("schedule.entry_not_found", "交换课程不存在", status=404)
            for swapped in affected_entries_for_move(db, counterpart):
                swapped.day, swapped.period_id = origin_day, origin_period
        db.flush()
        verification = validate_version(db, school_id, version_id)
        preview_issues = verification["issues"]
    finally:
        transaction.rollback()
    base["quality_change"] = {
        "soft_violations_delta": verification["soft_violations"] - baseline["soft_violations"],
        "soft_penalty_delta": baseline["score_delta"] - verification["score_delta"],
        "hard_conflicts": verification["hard_conflicts"],
    }
    if verification["hard_conflicts"]:
        return {
            **base,
            "level": "hard",
            "title": "完整课表校验发现硬冲突，禁止放置",
            "conflicts": preview_issues,
            "score_delta": -100,
            "affected_entry_ids": sorted(affected_ids),
        }
    warnings: list[dict[str, Any]] = preview_issues
    score_delta = -len(warnings)
    return {
        **base,
        "level": "soft" if warnings else "ok",
        "title": "可以放置，但课表质量会下降" if warnings else "可以直接放置",
        "conflicts": warnings,
        "score_delta": score_delta,
        "affected_entry_ids": sorted(affected_ids),
    }


def apply_command(
    db: Session,
    *,
    school_id: str,
    version_id: str,
    actor_id: str,
    command_type: str,
    expected_revision: int,
    payload: dict[str, Any],
    idempotency_key: str,
    allow_conflicting_draft: bool = False,
    source: str = "manual",
) -> tuple[ScheduleVersion, ScheduleCommand]:
    payload = {**payload, "_allow_conflicting_draft": allow_conflicting_draft, "_source": source}
    can_keep_conflicts = (
        allow_conflicting_draft
        and source == "manual"
        and command_type
        in {
            "MoveSession",
            "MoveWalkingGroup",
            "SwapSessions",
            "ChangeRoom",
            "ChangeTeacher",
        }
    )
    duplicate = db.scalar(
        select(ScheduleCommand).where(
            ScheduleCommand.school_id == school_id,
            ScheduleCommand.idempotency_key == idempotency_key,
        )
    )
    if duplicate:
        if (
            duplicate.version_id != version_id
            or duplicate.command_type != command_type
            or duplicate.payload != payload
        ):
            raise DomainError(
                "idempotency.key_reused",
                "同一幂等键不能用于不同的课表操作",
                status=409,
            )
        version = db.get(ScheduleVersion, duplicate.version_id)
        if version is None:
            raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
        return version, duplicate
    version = db.scalar(
        select(ScheduleVersion)
        .where(
            ScheduleVersion.id == version_id,
            ScheduleVersion.school_id == school_id,
        )
        .with_for_update()
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    if version.state not in {"editing", "draft", "incomplete_draft"}:
        raise DomainError("schedule.immutable", "当前状态的课表不可修改", status=409)
    if version.revision != expected_revision:
        raise DomainError(
            "schedule.revision_conflict",
            "课表已被其他用户修改",
            status=409,
            detail=f"当前版本号为 {version.revision}，请求基于 {expected_revision}。",
            remediation_links=[{"label": "刷新课表", "href": f"/schedule-versions/{version.id}"}],
        )

    inverse: dict[str, Any] = {}
    original_notes = {
        item.id: dict(item.notes or {}) for item in version_entries(db, school_id, version_id)
    }
    if command_type in {"MoveSession", "MoveWalkingGroup"}:
        entry = db.get(ScheduleEntry, payload.get("entry_id"))
        if entry is None or entry.version_id != version_id:
            raise DomainError("schedule.entry_not_found", "课程安排不存在", status=404)
        preview = preview_move(
            db,
            school_id,
            version_id,
            entry.id,
            int(payload["day"]),
            str(payload["period_id"]),
        )
        forbidden_codes = {
            "entry.locked",
            "session.duration_overrun",
            "session.non_teaching_day",
            "session.boundary",
        }
        if preview["level"] == "hard" and (
            not can_keep_conflicts
            or any(item["code"] in forbidden_codes for item in preview["conflicts"])
        ):
            raise DomainError(
                "schedule.hard_conflict",
                "移动会产生硬冲突",
                status=409,
                related_entities=preview["conflicts"],
            )
        affected = affected_entries_for_move(db, entry)
        inverse = {
            "entries": [
                {"entry_id": item.id, "day": item.day, "period_id": item.period_id}
                for item in affected
            ]
        }
        for item in affected:
            item.day = int(payload["day"])
            item.period_id = str(payload["period_id"])
            item.revision += 1

    elif command_type == "SwapSessions":
        left = db.get(ScheduleEntry, payload.get("entry_id"))
        right = db.get(ScheduleEntry, payload.get("swap_entry_id"))
        if (
            left is None
            or right is None
            or left.version_id != version_id
            or right.version_id != version_id
        ):
            raise DomainError("schedule.entry_not_found", "待交换课程不存在", status=404)
        if (
            len(affected_entries_for_move(db, left)) > 1
            or len(affected_entries_for_move(db, right)) > 1
        ):
            raise DomainError(
                "schedule.walking_swap_unsupported",
                "同步走班课程不能作为单节课程交换",
                status=409,
                detail="请使用走班组整体移动，避免拆散同步课程。",
            )
        left_preview = preview_move(
            db,
            school_id,
            version_id,
            left.id,
            right.day,
            right.period_id,
            right.id,
        )
        right_preview = preview_move(
            db,
            school_id,
            version_id,
            right.id,
            left.day,
            left.period_id,
            left.id,
        )
        if (left_preview["level"] == "hard" or right_preview["level"] == "hard") and (
            not can_keep_conflicts
            or any(
                item["code"]
                in {
                    "entry.locked",
                    "session.duration_overrun",
                    "session.non_teaching_day",
                    "session.boundary",
                }
                for item in [*left_preview["conflicts"], *right_preview["conflicts"]]
            )
        ):
            raise DomainError(
                "schedule.hard_conflict",
                "交换会产生硬冲突",
                status=409,
                related_entities=[
                    *left_preview["conflicts"],
                    *right_preview["conflicts"],
                ],
            )
        inverse = {
            "entries": [
                {"entry_id": left.id, "day": left.day, "period_id": left.period_id},
                {"entry_id": right.id, "day": right.day, "period_id": right.period_id},
            ]
        }
        left.day, right.day = right.day, left.day
        left.period_id, right.period_id = right.period_id, left.period_id
        left.revision += 1
        right.revision += 1

    elif command_type in {"ChangeRoom", "ChangeTeacher"}:
        entry = db.get(ScheduleEntry, payload.get("entry_id"))
        if entry is None or entry.version_id != version_id:
            raise DomainError("schedule.entry_not_found", "课程安排不存在", status=404)
        if entry.locked:
            raise DomainError("schedule.entry_locked", "请先解锁课程再修改资源", status=409)
        if command_type == "ChangeRoom":
            room = db.scalar(
                select(Room).where(Room.id == payload.get("room_id"), Room.school_id == school_id)
            )
            if room is None:
                raise DomainError("room.not_found", "教室不存在", status=404)
            inverse = {"entry_id": entry.id, "room_id": entry.room_id}
            entry.room_id = room.id
        else:
            teacher = db.scalar(
                select(Teacher).where(
                    Teacher.id == payload.get("teacher_id"),
                    Teacher.school_id == school_id,
                )
            )
            if teacher is None:
                raise DomainError("teacher.not_found", "教师不存在", status=404)
            subject_code = db.scalar(
                select(Subject.code)
                .join(CourseRequirement, CourseRequirement.subject_id == Subject.id)
                .where(
                    CourseRequirement.id == entry.requirement_id,
                    CourseRequirement.school_id == school_id,
                    Subject.school_id == school_id,
                )
            )
            if teacher.subject_code != subject_code:
                raise DomainError(
                    "teacher.subject_mismatch",
                    "教师任教学科与课程不符",
                    status=409,
                    detail="请选择任教学科与课程一致的教师。",
                )
            inverse = {"entry_id": entry.id, "teacher_id": entry.teacher_id}
            entry.teacher_id = teacher.id
        entry.revision += 1
        verification = validate_version(db, school_id, version_id)
        if verification["hard_conflicts"] and not can_keep_conflicts:
            raise DomainError(
                "schedule.hard_conflict",
                "修改会产生硬冲突",
                status=409,
                related_entities=verification["issues"],
            )

    elif command_type in {"LockSession", "UnlockSession"}:
        entry = db.get(ScheduleEntry, payload.get("entry_id"))
        if entry is None or entry.version_id != version_id:
            raise DomainError("schedule.entry_not_found", "课程安排不存在", status=404)
        inverse = {"entry_id": entry.id, "locked": entry.locked}
        entry.locked = command_type == "LockSession"
        entry.revision += 1

    elif command_type == "Undo":
        original = db.scalar(
            select(ScheduleCommand).where(
                ScheduleCommand.id == payload.get("command_id"),
                ScheduleCommand.version_id == version_id,
            )
        )
        if original is None:
            raise DomainError("schedule.command_not_found", "待撤销操作不存在", status=404)
        if original.command_type == "Undo":
            raise DomainError("schedule.command_not_reversible", "不能撤销撤销操作", status=409)
        already_reverted = db.scalar(
            select(ScheduleCommand.id).where(ScheduleCommand.reverts_command_id == original.id)
        )
        if already_reverted:
            raise DomainError("schedule.command_already_reverted", "该操作已经撤销", status=409)
        later = db.scalar(
            select(ScheduleCommand.id).where(
                ScheduleCommand.version_id == version_id,
                ScheduleCommand.created_at > original.created_at,
                ScheduleCommand.command_type != "Undo",
            )
        )
        if later:
            raise DomainError(
                "schedule.undo_stale",
                "该操作之后已有其他修改，不能直接撤销",
                status=409,
            )
        inverse = {"command_id": original.id}
        if "entries" in original.inverse_payload:
            for state in original.inverse_payload["entries"]:
                entry = db.get(ScheduleEntry, state["entry_id"])
                if entry:
                    entry.day = state["day"]
                    entry.period_id = state["period_id"]
                    entry.revision += 1
        elif "entry_id" in original.inverse_payload:
            entry = db.get(ScheduleEntry, original.inverse_payload["entry_id"])
            if entry:
                if "room_id" in original.inverse_payload:
                    entry.room_id = original.inverse_payload["room_id"]
                if "teacher_id" in original.inverse_payload:
                    entry.teacher_id = original.inverse_payload["teacher_id"]
                if "locked" in original.inverse_payload:
                    entry.locked = original.inverse_payload["locked"]
                entry.revision += 1
        else:
            raise DomainError("schedule.command_not_reversible", "该操作无法自动撤销", status=409)
        for entry_id, notes in original.inverse_payload.get("notes_before", {}).items():
            restored = db.get(ScheduleEntry, entry_id)
            if restored is not None:
                restored.notes = dict(notes)
    else:
        raise DomainError("schedule.command_unsupported", "不支持的课表操作")

    changed_ids = {item["entry_id"] for item in inverse.get("entries", [])}
    if inverse.get("entry_id"):
        changed_ids.add(inverse["entry_id"])
    field_changes = {
        "MoveSession": ["day", "period_id"],
        "MoveWalkingGroup": ["day", "period_id"],
        "SwapSessions": ["day", "period_id"],
        "ChangeRoom": ["room_id"],
        "ChangeTeacher": ["teacher_id"],
    }.get(command_type, [])
    if field_changes:
        inverse["notes_before"] = {key: original_notes[key] for key in changed_ids}
        for key in changed_ids:
            changed = db.get(ScheduleEntry, key)
            if changed is not None:
                marked = set((changed.notes or {}).get("manual_fields", []))
                before = next(
                    (state for state in inverse.get("entries", []) if state["entry_id"] == key),
                    inverse,
                )
                changed_fields = {
                    field for field in field_changes if getattr(changed, field) != before.get(field)
                }
                marked = (
                    marked | set(field_changes) if source == "manual" else marked - changed_fields
                )
                changed.notes = {**(changed.notes or {}), "manual_fields": sorted(marked)}
    db.flush()
    verification = validate_version(db, school_id, version_id)
    structurally_invalid = {
        "session.slot_invalid",
        "session.non_teaching_day",
        "session.duration_overrun",
        "teacher.reference_invalid",
        "room.reference_invalid",
    }
    if can_keep_conflicts and any(
        item["code"] in structurally_invalid for item in verification["issues"]
    ):
        raise DomainError(
            "schedule.invalid_reference",
            "冲突草稿不能包含无效引用或节次",
            status=409,
            related_entities=verification["issues"],
        )
    if command_type != "Undo" and verification["hard_conflicts"] and not can_keep_conflicts:
        raise DomainError(
            "schedule.hard_conflict",
            "操作未通过完整课表校验",
            status=409,
            related_entities=verification["issues"],
        )
    version.revision += 1
    if verification["hard_conflicts"]:
        version.state = "incomplete_draft"
    elif version.state == "incomplete_draft":
        version.state = "draft"
    from backend.services.soft_strategy import refresh_strategy_review

    refresh_strategy_review(
        version, verification["issues"], version_entries(db, school_id, version_id)
    )
    command = ScheduleCommand(
        school_id=school_id,
        version_id=version_id,
        command_type=command_type,
        expected_revision=expected_revision,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        payload=payload,
        inverse_payload=inverse,
        resulting_revision=version.revision,
        reverts_command_id=(str(payload.get("command_id")) if command_type == "Undo" else None),
    )
    db.add(command)
    db.flush()
    if command_type == "Undo":
        validate_version(db, school_id, version_id)
    return version, command


def _rule_issues(
    db: Session,
    *,
    school_id: str,
    version: ScheduleVersion,
    entries: list[ScheduleEntry],
    periods: list[Period],
    effective_from: date,
    effective_to: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rules = list(
        db.scalars(
            select(RuleRecord).where(
                RuleRecord.school_id == school_id,
                RuleRecord.term_id == version.term_id,
                RuleRecord.enabled.is_(True),
                (RuleRecord.effective_from.is_(None) | (RuleRecord.effective_from <= effective_to)),
                (RuleRecord.effective_to.is_(None) | (RuleRecord.effective_to >= effective_from)),
            )
        )
    )
    if version.snapshot_id:
        snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
        if snapshot:
            from backend.services.preference_overrides import override_rules

            policy_plan = SchedulePlan(
                school_id=school_id,
                term_id=version.term_id,
                scope={"preference_changes": snapshot.payload.get("preference_changes") or {}},
            )
            rules = override_rules(db, policy_plan, rules)
    requirements = {
        item.id: item
        for item in db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == school_id,
                CourseRequirement.term_id == version.term_id,
            )
        )
    }
    teachers = {
        item.id: item for item in db.scalars(select(Teacher).where(Teacher.school_id == school_id))
    }
    admin_classes = {
        item.id: item
        for item in db.scalars(select(AdminClass).where(AdminClass.school_id == school_id))
    }
    teaching_classes = {
        item.id: item
        for item in db.scalars(select(TeachingClass).where(TeachingClass.school_id == school_id))
    }
    period_sequence = {item.id: item.sequence for item in periods}
    hard: list[dict[str, Any]] = []
    soft: list[dict[str, Any]] = []

    def selected(rule: RuleRecord) -> list[ScheduleEntry]:
        scope = rule.scope
        result: list[ScheduleEntry] = []
        for entry in entries:
            requirement = requirements.get(entry.requirement_id)
            teacher = teachers.get(entry.teacher_id)
            target = (
                admin_classes.get(entry.target_id)
                if entry.target_type == "admin_class"
                else teaching_classes.get(entry.target_id)
            )
            target_grade = getattr(target, "grade", None)
            scoped_grade = scope.get("grade") or (
                scope.get("value") if scope.get("type") == "grade" else None
            )
            matches = (
                scope.get("type") == "all"
                or (scope.get("type") == "grade" and scoped_grade == target_grade)
                or entry.requirement_id in scope.get("requirement_ids", [])
                or entry.teacher_id in scope.get("teacher_ids", [])
                or entry.target_id in scope.get("target_ids", [])
                or (
                    scope.get("type") == "teacher_group"
                    and teacher is not None
                    and scope.get("subject_code") == teacher.subject_code
                    and (not scope.get("grade") or scope.get("grade") in teacher.grade_ids)
                )
                or (scope.get("type") == "activity" and scope.get("value") in {"全校", "all"})
            )
            if not matches and requirement is not None:
                matches = requirement.id in rule.parameters.get("requirement_ids", [])
            if matches and (not scoped_grade or target is None or target_grade == scoped_grade):
                result.append(entry)
        return result

    def add(
        rule: RuleRecord,
        code: str,
        title: str,
        detail: str,
        related: list[dict[str, Any]],
        *,
        count: int = 1,
    ) -> None:
        target = hard if rule.hardness == "hard" else soft
        target.append(
            {
                "level": "error" if rule.hardness == "hard" else "warning",
                "code": code,
                "title": title,
                "detail": detail,
                "related_entities": [
                    {"type": "rule", "id": rule.id},
                    *related,
                ],
                "remediation": ["调整课程时间或修改规则"],
                "weight": rule.weight_level,
                "penalty": count * rule.weight_level,
            }
        )

    for rule in rules:
        affected = selected(rule)
        starts = {
            entry.id: (entry.day, period_sequence.get(entry.period_id, -1)) for entry in affected
        }
        by_requirement: dict[str, list[ScheduleEntry]] = defaultdict(list)
        for entry in affected:
            by_requirement[entry.requirement_id].append(entry)
        if rule.rule_type in {"resource_unavailable", "fixed_activity"}:
            blocked = {str(item) for item in rule.parameters.get("slots", [])}
            violating = []
            for entry in affected:
                coverage = period_coverage(periods, entry.period_id, entry.duration)
                keys = {
                    key
                    for period_id in coverage
                    for key in (
                        f"{entry.day}:{period_id}",
                        f"{entry.day}:{period_sequence.get(period_id)}",
                    )
                }
                if keys.intersection(blocked):
                    violating.append(entry)
            if violating:
                add(
                    rule,
                    (
                        "rule.fixed_activity"
                        if rule.rule_type == "fixed_activity"
                        else "rule.resource_unavailable"
                    ),
                    (
                        "课程占用了固定活动时段"
                        if rule.rule_type == "fixed_activity"
                        else "课程占用了规则禁止时段"
                    ),
                    f"共有 {len(violating)} 节课程占用了禁止时段。",
                    [{"type": "schedule_entry", "id": item.id} for item in violating],
                    count=len(violating),
                )
        elif rule.rule_type == "fixed_time":
            target = str(rule.parameters.get("slot", ""))
            occurrence = int(rule.parameters.get("occurrence", 0))
            violating = [
                item
                for item in affected
                if item.occurrence == occurrence
                and target
                not in {
                    f"{item.day}:{item.period_id}",
                    f"{item.day}:{period_sequence.get(item.period_id)}",
                }
            ]
            if violating:
                add(
                    rule,
                    "rule.fixed_time",
                    "课程未安排在固定时间",
                    f"共有 {len(violating)} 节课程没有位于 {target}。",
                    [{"type": "schedule_entry", "id": item.id} for item in violating],
                    count=len(violating),
                )
        elif rule.rule_type in {"simultaneous", "not_simultaneous"}:
            requirement_ids = list(rule.parameters.get("requirement_ids", []))
            groups = [by_requirement.get(item, []) for item in requirement_ids]
            violations = 0
            if rule.rule_type == "simultaneous":
                for occurrence in range(min((len(item) for item in groups), default=0)):
                    group_starts = {
                        starts[group[occurrence].id] for group in groups if occurrence < len(group)
                    }
                    if len(group_starts) > 1:
                        violations += 1
            else:
                rule_coverage = {
                    item.id: {
                        (item.day, period_id)
                        for period_id in period_coverage(periods, item.period_id, item.duration)
                    }
                    for group in groups
                    for item in group
                }
                for group_index, left_group in enumerate(groups):
                    for right_group in groups[group_index + 1 :]:
                        violations += sum(
                            bool(rule_coverage[left.id].intersection(rule_coverage[right.id]))
                            for left in left_group
                            for right in right_group
                        )
            if violations:
                add(
                    rule,
                    f"rule.{rule.rule_type}",
                    "同步关系不满足" if rule.rule_type == "simultaneous" else "课程发生同排",
                    f"共有 {violations} 组课程违反时间关系。",
                    [],
                    count=violations,
                )
        elif rule.rule_type == "daily_maximum":
            maximum = int(rule.parameters.get("maximum", 1))
            violations = sum(
                max(0, count - maximum)
                for group in by_requirement.values()
                for count in {
                    day: sum(item.duration for item in group if item.day == day)
                    for day in {item.day for item in group}
                }.values()
            )
            if violations:
                add(
                    rule,
                    "rule.daily_maximum",
                    "课程单日次数超过上限",
                    f"超出规则上限 {violations} 次。",
                    [],
                    count=violations,
                )
        elif rule.rule_type == "minimum_distribution":
            minimum = int(rule.parameters.get("days", 1))
            shortfall = sum(
                max(0, minimum - len({item.day for item in group}))
                for group in by_requirement.values()
            )
            if shortfall:
                add(
                    rule,
                    "rule.minimum_distribution",
                    "课程分布天数不足",
                    f"距离最低分布要求还差 {shortfall} 天。",
                    [],
                    count=shortfall,
                )
        elif rule.rule_type == "precedence":
            before = by_requirement.get(str(rule.parameters.get("before_requirement_id")), [])
            after = by_requirement.get(str(rule.parameters.get("after_requirement_id")), [])
            occurrence = int(rule.parameters.get("occurrence", 0))
            preceding = next((item for item in before if item.occurrence == occurrence), None)
            following = next((item for item in after if item.occurrence == occurrence), None)
            if (
                preceding
                and following
                and (starts[preceding.id][0], starts[preceding.id][1] + preceding.duration)
                > starts[following.id]
            ):
                add(rule, "rule.precedence", "课程先后顺序不满足", "前置课程没有先出现。", [])
        elif rule.rule_type == "consecutive":
            violations = 0
            block_length = int(
                rule.parameters.get(
                    "block_length",
                    rule.parameters.get("duration", 2),
                )
            )
            expected_blocks = int(rule.parameters.get("block_occurrences_per_week", 1))
            expected_singles = rule.parameters.get("single_occurrences_per_week")
            for group in by_requirement.values():
                actual_blocks = sum(1 for entry in group if entry.duration == block_length)
                violations += abs(expected_blocks - actual_blocks)
                if expected_singles is not None:
                    actual_singles = sum(1 for entry in group if entry.duration == 1)
                    violations += abs(int(expected_singles) - actual_singles)
                violations += sum(1 for entry in group if entry.duration not in {1, block_length})
            if violations:
                add(
                    rule,
                    "rule.consecutive",
                    "连堂次数或长度不符合配置",
                    f"共有 {violations} 处连堂组成不匹配。",
                    [],
                    count=violations,
                )
        elif rule.rule_type in {"teacher_continuity", "teacher_compactness"}:
            by_teacher_day: dict[tuple[str, int], set[int]] = defaultdict(set)
            for entry in affected:
                for period_id in period_coverage(periods, entry.period_id, entry.duration):
                    by_teacher_day[(entry.teacher_id, entry.day)].add(period_sequence[period_id])
            violations = 0
            for sequences in by_teacher_day.values():
                ordered_sequences = sorted(sequences)
                if rule.rule_type == "teacher_continuity":
                    maximum = int(rule.parameters.get("maximum", 1))
                    run = best = 0
                    previous = None
                    for sequence in ordered_sequences:
                        run = run + 1 if previous is not None and sequence == previous + 1 else 1
                        best = max(best, run)
                        previous = sequence
                    violations += max(0, best - maximum)
                elif ordered_sequences:
                    violations += len(
                        set(range(ordered_sequences[0], ordered_sequences[-1] + 1)) - sequences
                    )
            if violations:
                add(
                    rule,
                    f"rule.{rule.rule_type}",
                    "教师连续授课超限"
                    if rule.rule_type == "teacher_continuity"
                    else "教师课表存在空堂",
                    f"共发现 {violations} 处违反项。",
                    [],
                    count=violations,
                )
        elif rule.rule_type == "slot_preference":
            preferred = {str(value) for value in rule.parameters.get("slots", [])}
            violating = [
                entry
                for entry in affected
                if not preferred.intersection(
                    {
                        f"{entry.day}:{entry.period_id}",
                        f"{entry.day}:{period_sequence.get(entry.period_id)}",
                    }
                )
            ]
            if violating:
                add(
                    rule,
                    "rule.slot_preference",
                    "课程未安排在偏好节次",
                    f"共有 {len(violating)} 次课未满足指定节次偏好。",
                    [{"type": "schedule_entry", "id": entry.id} for entry in violating],
                    count=len(violating),
                )
        elif rule.rule_type == "morning_preference":
            violations = sum(
                1
                for item in affected
                if any(
                    next(
                        (
                            period.segment not in {"morning", "early_study"}
                            for period in periods
                            if period.id == period_id
                        ),
                        True,
                    )
                    for period_id in period_coverage(periods, item.period_id, item.duration)
                )
            )
            if violations:
                add(
                    rule,
                    "rule.morning_preference",
                    "课程未优先安排在上午",
                    f"共有 {violations} 节课程位于下午。",
                    [],
                    count=violations,
                )
        elif rule.rule_type == "preserve_base_schedule" and version.parent_version_id:
            parent = {
                (item.requirement_id, item.occurrence): (item.day, item.period_id)
                for item in version_entries(db, school_id, version.parent_version_id)
            }
            changed = [
                item
                for item in affected
                if parent.get((item.requirement_id, item.occurrence)) != (item.day, item.period_id)
            ]
            if changed:
                add(
                    rule,
                    "rule.preserve_base_schedule",
                    "课程偏离基础课表",
                    f"共有 {len(changed)} 节课程发生变化。",
                    [{"type": "schedule_entry", "id": item.id} for item in changed],
                    count=len(changed),
                )
    return hard, soft


def validate_version(
    db: Session,
    school_id: str,
    version_id: str,
    *,
    effective_from: date | None = None,
    effective_to: date | None = None,
) -> dict[str, Any]:
    version = db.scalar(
        select(ScheduleVersion)
        .where(ScheduleVersion.id == version_id, ScheduleVersion.school_id == school_id)
        .with_for_update()
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    entries = version_entries(db, school_id, version_id)
    periods = list(
        db.scalars(
            select(Period)
            .where(
                Period.school_id == school_id,
                Period.term_id == version.term_id,
            )
            .order_by(Period.sequence)
        )
    )
    term = db.scalar(select(Term).where(Term.id == version.term_id, Term.school_id == school_id))
    if term is None:
        raise DomainError("term.not_found", "课表所属学期不存在", status=409)
    validation_from = effective_from or version.effective_from or term.starts_on
    validation_to = effective_to or version.effective_to or term.ends_on
    issues: list[dict[str, Any]] = []
    period_sequence_by_id = {item.id: item.sequence for item in periods}
    resource_slots: dict[tuple[str, str, int, str], list[str]] = defaultdict(list)
    walking_slots: dict[tuple[str, int], set[tuple[int, str]]] = defaultdict(set)
    slot_snapshot = db.get(ScheduleSnapshot, version.snapshot_id) if version.snapshot_id else None
    allowed_slots = (
        {(int(slot["day"]), str(slot["id"])) for slot in slot_snapshot.payload.get("slots", [])}
        if slot_snapshot
        else set()
    )
    subject_rows = db.execute(
            select(CourseRequirement.id, Subject.code)
            .join(Subject, Subject.id == CourseRequirement.subject_id)
            .where(
                CourseRequirement.school_id == school_id,
                Subject.school_id == school_id,
                CourseRequirement.term_id == version.term_id,
            )
        ).all()
    subject_by_requirement = {row[0]: row[1] for row in subject_rows}
    if slot_snapshot:
        subject_by_requirement.update(
            {
                str(row["id"]): str(row["subject_code"])
                for row in slot_snapshot.payload.get("requirements", [])
                if row.get("subject_code")
            }
        )
    for entry in entries:
        if allowed_slots and (entry.day, entry.period_id) not in allowed_slots:
            issues.append(
                {
                    "level": "error",
                    "code": "session.slot_invalid",
                    "title": "课程节次不属于课表作息",
                    "detail": f"课程安排 {entry.id} 的星期和节次组合无效。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["选择课表作息中的有效节次"],
                }
            )
        if entry.day not in term.teaching_days:
            issues.append(
                {
                    "level": "error",
                    "code": "session.non_teaching_day",
                    "title": "课程位于非教学日",
                    "detail": str(entry.day),
                    "related_entities": [],
                    "remediation": ["移动到教学日"],
                }
            )
        covered_period_ids = period_coverage(periods, entry.period_id, entry.duration)
        if not covered_period_ids:
            issues.append(
                {
                    "level": "error",
                    "code": "session.duration_overrun",
                    "title": "连堂课程超出当天节次",
                    "detail": f"课程安排 {entry.id} 的持续节数无法容纳。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["移动到更早的节次"],
                }
            )
            continue
        covered_keys = {
            key
            for occupied_period_id in covered_period_ids
            for key in (
                f"{entry.day}:{occupied_period_id}",
                f"{entry.day}:{period_sequence_by_id[occupied_period_id]}",
            )
        }
        teacher = db.scalar(
            select(Teacher).where(
                Teacher.id == entry.teacher_id,
                Teacher.school_id == school_id,
            )
        )
        room = (
            db.scalar(
                select(Room).where(
                    Room.id == entry.room_id,
                    Room.school_id == school_id,
                )
            )
            if entry.room_id
            else None
        )
        if teacher is None:
            issues.append(
                {
                    "level": "error",
                    "code": "teacher.reference_invalid",
                    "title": "课程引用的教师无效",
                    "detail": f"课程安排 {entry.id} 的教师不存在或属于其他学校。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["重新选择教师"],
                }
            )
        elif teacher.subject_code != subject_by_requirement.get(entry.requirement_id):
            issues.append(
                {
                    "level": "error",
                    "code": "teacher.subject_mismatch",
                    "title": "教师任教学科与课程不符",
                    "detail": f"{teacher.name}的任教学科为{teacher.subject_code}，不能承担本课程。",
                    "related_entities": [
                        {"type": "schedule_entry", "id": entry.id},
                        {"type": "teacher", "id": teacher.id},
                    ],
                    "remediation": ["选择任教学科与课程一致的教师"],
                }
            )
        if teacher is not None and covered_keys.intersection(teacher.unavailable_slots):
            issues.append(
                {
                    "level": "error",
                    "code": "teacher.unavailable",
                    "title": "课程占用了教师不可排时间",
                    "detail": f"{teacher.name} 在课程安排 {entry.id} 的时段不可排。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["移动课程或调整教师"],
                }
            )
        if entry.room_id and room is None:
            issues.append(
                {
                    "level": "error",
                    "code": "room.reference_invalid",
                    "title": "课程引用的教室无效",
                    "detail": f"课程安排 {entry.id} 的教室不存在或属于其他学校。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["重新选择教室"],
                }
            )
        elif room and covered_keys.intersection(room.unavailable_slots):
            issues.append(
                {
                    "level": "error",
                    "code": "room.unavailable",
                    "title": "课程占用了教室不可用时间",
                    "detail": f"{room.name} 在课程安排 {entry.id} 的时段不可用。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["移动课程或更换教室"],
                }
            )
        student_count = len(student_ids_for_entry(db, entry))
        if entry.target_type == "admin_class":
            target = db.get(AdminClass, entry.target_id)
            student_count = max(student_count, target.student_count if target else 0)
        if room and student_count > room.capacity:
            issues.append(
                {
                    "level": "error",
                    "code": "room.capacity",
                    "title": "教室容量不足",
                    "detail": f"{room.name} 容量 {room.capacity}，无法容纳本课程学生。",
                    "related_entities": [{"type": "schedule_entry", "id": entry.id}],
                    "remediation": ["更换容量足够的教室"],
                }
            )
        for occupied_period_id in covered_period_ids:
            resource_slots[("teacher", entry.teacher_id, entry.day, occupied_period_id)].append(
                entry.id
            )
            resource_slots[
                (
                    "target",
                    f"{entry.target_type}:{entry.target_id}",
                    entry.day,
                    occupied_period_id,
                )
            ].append(entry.id)
            if entry.room_id:
                resource_slots[("room", entry.room_id, entry.day, occupied_period_id)].append(
                    entry.id
                )
            for student_id in student_ids_for_entry(db, entry):
                resource_slots[("student", student_id, entry.day, occupied_period_id)].append(
                    entry.id
                )
        if entry.walking_group_id:
            walking_slots[(entry.walking_group_id, entry.occurrence)].add(
                (entry.day, entry.period_id)
            )
    for (resource_type, _resource_id, _, _), entry_ids in resource_slots.items():
        if len(entry_ids) > 1:
            resource_label = {
                "teacher": "教师",
                "target": "班级",
                "room": "教室",
                "student": "学生",
            }[resource_type]
            issues.append(
                {
                    "level": "error",
                    "code": f"{resource_type}.double_booking",
                    "title": f"{resource_label}课程冲突",
                    "detail": f"同一{resource_label}在同一时段被安排了多次课程。",
                    "related_entities": [
                        {"type": "schedule_entry", "id": entry_id} for entry_id in entry_ids
                    ],
                    "remediation": ["移动或交换冲突课程"],
                }
            )
    for (group_id, _), slots in walking_slots.items():
        if len(slots) > 1:
            issues.append(
                {
                    "level": "error",
                    "code": "walking_group.not_synchronized",
                    "title": "同步走班组没有同时上课",
                    "detail": f"走班组 {group_id} 的组内课程被拆开。",
                    "related_entities": [{"type": "walking_group", "id": group_id}],
                    "remediation": ["整体移动走班组"],
                }
            )
    snapshot: ScheduleSnapshot | None = None
    expected = {
        requirement.id: requirement.weekly_lessons
        for requirement in db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == school_id,
                CourseRequirement.term_id == version.term_id,
            )
        )
    }
    if version.snapshot_id:
        snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
        if snapshot is not None:
            snapshot_counts = {
                str(item["id"]): int(item["weekly_lessons"])
                for item in snapshot.payload.get("requirements", [])
            }
            if snapshot_counts:
                expected = snapshot_counts
    actual: Counter[str] = Counter()
    for entry in entries:
        actual[entry.requirement_id] += entry.duration
    for requirement_id, count in expected.items():
        if actual[requirement_id] != count:
            issues.append(
                {
                    "level": "error",
                    "code": "requirement.lesson_count",
                    "title": "课程周课时不完整",
                    "detail": (
                        f"课程需求 {requirement_id} 应排 {count} 节，"
                        f"实际 {actual[requirement_id]} 节。"
                    ),
                    "related_entities": [{"type": "course_requirement", "id": requirement_id}],
                    "remediation": ["补排缺失课程", "重新运行局部排课"],
                }
            )
    policy_hard: list[dict[str, Any]] = []
    policy_soft: list[dict[str, Any]] = []
    if snapshot is not None:
        snapshot_requirements = {
            str(item["id"]): item for item in snapshot.payload.get("requirements", [])
        }
        bands_by_slot = {
            (int(item["day"]), str(item["id"])): {
                str(band_id) for band_id in item.get("time_band_ids", [])
            }
            for item in snapshot.payload.get("slots", [])
        }
        for entry in entries:
            requirement = snapshot_requirements.get(entry.requirement_id, {})
            covered_ids = period_coverage(periods, entry.period_id, entry.duration)
            occupied_bands = {
                band_id
                for period_id in covered_ids
                for band_id in bands_by_slot.get((entry.day, period_id), set())
            }
            for band_id, preference in requirement.get("time_preferences", {}).items():
                if isinstance(preference, dict):
                    policy = str(preference.get("policy", "neutral"))
                    priority = int(preference.get("priority", 5))
                else:
                    policy = str(preference)
                    priority = 5
                violated = (policy in {"avoid", "forbidden"} and band_id in occupied_bands) or (
                    policy == "preferred" and band_id not in occupied_bands
                )
                if not violated:
                    continue
                policy_label = {
                    "preferred": "优先占用",
                    "avoid": "尽量避开",
                    "forbidden": "禁止",
                }.get(policy, policy)
                item = {
                    "level": "error" if policy == "forbidden" else "warning",
                    "code": f"course_time_policy.{policy}",
                    "title": (
                        "课程占用了禁止时段" if policy == "forbidden" else "课程时段偏好未满足"
                    ),
                    "detail": (
                        f"课程安排 {entry.id} 未能满足时间组 {band_id} 的{policy_label}策略。"
                    ),
                    "related_entities": [
                        {"type": "schedule_entry", "id": entry.id},
                        {
                            "type": "course_requirement",
                            "id": entry.requirement_id,
                        },
                    ],
                    "remediation": ["调整其他课程或降低该时段策略优先级"],
                    "penalty": (
                        int(requirement.get("importance_weight", 1)) * priority
                        if policy != "forbidden"
                        else 0
                    ),
                }
                (policy_hard if policy == "forbidden" else policy_soft).append(item)
    rule_hard, rule_soft = _rule_issues(
        db,
        school_id=school_id,
        version=version,
        entries=entries,
        periods=periods,
        effective_from=validation_from,
        effective_to=validation_to,
    )
    from backend.services.version_constraints import teacher_issues

    teachers = list(db.scalars(select(Teacher).where(Teacher.school_id == school_id)))
    teacher_findings = teacher_issues(entries, periods, teachers)
    hard_issues = [
        *issues,
        *rule_hard,
        *policy_hard,
        *[item for item in teacher_findings if item["level"] == "error"],
    ]
    soft_issues = [
        *rule_soft,
        *policy_soft,
        *[item for item in teacher_findings if item["level"] != "error"],
    ]
    all_issues = [*hard_issues, *soft_issues]
    score_delta = -sum(int(item.get("penalty", 0)) for item in soft_issues)
    result = {
        "valid": not hard_issues,
        "hard_conflicts": len(hard_issues),
        "soft_violations": len(soft_issues),
        "score_delta": score_delta,
        "issues": all_issues,
        "rule_evidence": [
            {
                "code": item["code"],
                "related_entities": item["related_entities"],
                "penalty": item.get("penalty", 0),
            }
            for item in [*rule_hard, *policy_hard, *soft_issues]
        ],
        "entry_count": len(entries),
    }
    if snapshot and snapshot.payload.get("requirements") is not None:
        from backend.services.schedule_quality import measure_quality

        result["quality"] = {
            **measure_quality(entries, periods, teachers, snapshot),
            "hard_conflicts": len(hard_issues),
            "soft_violations": len(soft_issues),
            "soft_penalty": -score_delta,
        }
    version.validation_version = 2
    from backend.services.soft_strategy import refresh_strategy_review

    result["strategy_review"] = refresh_strategy_review(version, all_issues, entries)
    version.validation_report = result
    return result


def publish_version(
    db: Session,
    *,
    school_id: str,
    version_id: str,
    actor_id: str,
    name: str,
    effective_from: date,
    effective_to: date,
    expected_revision: int,
) -> ScheduleVersion:
    version = db.scalar(
        select(ScheduleVersion)
        .where(ScheduleVersion.id == version_id, ScheduleVersion.school_id == school_id)
        .with_for_update()
    )
    if version is None:
        raise DomainError("schedule.version_not_found", "课表版本不存在", status=404)
    if version.revision != expected_revision:
        raise DomainError("schedule.revision_conflict", "课表已被其他用户修改", status=409)
    if version.state == "published":
        return version
    if version.state not in {"draft", "editing", "incomplete_draft"}:
        raise DomainError("schedule.not_publishable", "当前版本状态不可发布", status=409)
    requested = EffectiveDateRange(effective_from, effective_to)
    term = db.scalar(
        select(Term)
        .where(Term.id == version.term_id, Term.school_id == school_id)
        .with_for_update()
    )
    if term is None:
        raise DomainError("term.not_found", "课表所属学期不存在", status=409)
    if requested.starts_on < term.starts_on or requested.ends_on > term.ends_on:
        raise DomainError(
            "schedule.effective_range_invalid",
            "课表生效日期必须位于学期日期内",
            status=409,
        )
    existing = list(
        db.scalars(
            select(ScheduleVersion).where(
                ScheduleVersion.school_id == school_id,
                ScheduleVersion.term_id == version.term_id,
                ScheduleVersion.state == "published",
                ScheduleVersion.id != version.id,
                ScheduleVersion.effective_from.is_not(None),
                ScheduleVersion.effective_to.is_not(None),
                and_(
                    ScheduleVersion.effective_from <= effective_to,
                    ScheduleVersion.effective_to >= effective_from,
                ),
            )
        )
    )
    if existing:
        raise DomainError(
            "schedule.effective_overlap",
            "生效日期与已发布课表重叠",
            status=409,
            related_entities=[{"type": "schedule_version", "id": item.id} for item in existing],
        )
    result = validate_version(
        db,
        school_id,
        version_id,
        effective_from=effective_from,
        effective_to=effective_to,
    )
    if not result["valid"]:
        raise DomainError(
            "schedule.validation_failed",
            "发布前最终检查未通过",
            status=409,
            detail=f"仍有 {result['hard_conflicts']} 个硬冲突或未完成项。",
            related_entities=result["issues"],
        )
    if result["soft_violations"] and result["strategy_review"]["status"] != "accepted":
        raise DomainError(
            "schedule.strategy_required",
            "请先回答未满足软限制的处理策略",
            status=409,
            detail=result["strategy_review"]["question"],
            related_entities=result["issues"],
        )
    if version.state == "incomplete_draft":
        ensure_transition(version.state, "draft")
        version.state = "draft"
    elif version.state == "editing":
        ensure_transition(version.state, "draft")
        version.state = "draft"
    ensure_transition(version.state, "pending_validation")
    version.state = "pending_validation"
    ensure_transition(version.state, "published")
    version.state = "published"
    version.name = name
    version.effective_from = requested.starts_on
    version.effective_to = requested.ends_on
    version.published_at = datetime.now(UTC)
    version.published_by = actor_id
    version.revision += 1
    return version
