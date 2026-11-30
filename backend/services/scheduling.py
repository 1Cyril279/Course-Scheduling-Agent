from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    JobEvent,
    Period,
    Room,
    RuleRecord,
    ScheduleEntry,
    ScheduleJob,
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
from backend.modules.academic.domain import Slot
from backend.modules.rules.domain import RuleDefinition
from backend.modules.scheduling.domain import SessionDemand
from backend.modules.timetable.domain import ensure_transition
from backend.services.job_execution import leased_task
from backend.services.precheck import calculate_readiness
from backend.services.schedule_config import (
    assigned_periods,
    ensure_priority_scheme,
    published_config,
)
from backend.shared.config import get_settings
from backend.shared.errors import DomainError
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator

logger = logging.getLogger("scheduler.jobs")


def local_scope_entries(entries: list[Any], scope: str, object_id: str) -> list[Any]:
    """Return the entries that seed a local replan.

    This helper is shared by the preview route and snapshot creation.  Keeping
    the matching rules in one place prevents the preview from promising a
    synchronized walking-group expansion that the worker does not actually
    receive.
    """
    if scope == "course":
        return [entry for entry in entries if object_id in {entry.id, entry.requirement_id}]
    if scope == "class":
        return [entry for entry in entries if entry.target_id == object_id]
    if scope == "teacher":
        return [entry for entry in entries if entry.teacher_id == object_id]
    if scope == "room":
        return [entry for entry in entries if entry.room_id == object_id]
    if scope == "day":
        return [entry for entry in entries if str(entry.day) == object_id]
    if scope == "walking_group":
        return [entry for entry in entries if entry.walking_group_id == object_id]
    return []


def expand_local_scope(entries: list[Any], seeds: list[Any]) -> tuple[list[Any], list[str]]:
    """Expand local-replan seeds to whole requirements and synchronized groups."""
    reasons: list[str] = []
    requirement_ids = {entry.requirement_id for entry in seeds}
    effective = {entry.id: entry for entry in entries if entry.requirement_id in requirement_ids}
    if len(effective) > len(seeds):
        reasons.append("同一课程需求的其他课次一并调整")
    group_keys = {
        (entry.walking_group_id, entry.occurrence)
        for entry in effective.values()
        if entry.walking_group_id
    }
    if group_keys:
        added = False
        for entry in entries:
            if entry.walking_group_id and (entry.walking_group_id, entry.occurrence) in group_keys:
                if entry.id not in effective:
                    effective[entry.id] = entry
                    added = True
        if added:
            reasons.append("同步走班组的其他教学班一并调整")
    return sorted(effective.values(), key=lambda item: item.id), reasons


def inherited_schedule_notes(
    base_entry: ScheduleEntry | None,
    *,
    day: int,
    period_id: str,
    teacher_id: str,
    room_id: str | None,
) -> dict[str, Any]:
    """Carry provenance forward while dropping manual markers for AI changes."""
    if base_entry is None:
        return {}
    notes = dict(base_entry.notes or {})
    manual_fields = notes.get("manual_fields", [])
    current_values = {
        "day": day,
        "period_id": period_id,
        "teacher_id": teacher_id,
        "room_id": room_id,
    }
    notes["manual_fields"] = [
        field
        for field in dict.fromkeys(manual_fields if isinstance(manual_fields, list) else [])
        if field in current_values and getattr(base_entry, field) == current_values[field]
    ]
    return notes


def dominant_tier_weights(
    tiers: list[dict[str, Any]],
    course_loads: dict[str, int],
) -> dict[str, int]:
    """Build bounded weights where one higher-tier miss dominates all lower-tier misses."""
    result: dict[str, int] = {}
    lower_tier_budget = 0
    for tier in sorted(tiers, key=lambda item: int(item.get("rank", 999)), reverse=True):
        code = str(tier.get("code", ""))
        configured = max(1, int(tier.get("weight", 1)))
        weight = min(1_000_000_000, max(configured, lower_tier_budget + 1))
        result[code] = weight
        maximum_policy_priority = 5
        lower_tier_budget = min(
            999_999_999,
            lower_tier_budget
            + max(0, course_loads.get(code, 0)) * maximum_policy_priority * weight,
        )
    return result


def add_job_event(
    db: Session,
    job: ScheduleJob,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    sequence = db.scalar(
        update(ScheduleJob)
        .where(
            ScheduleJob.id == job.id,
            ScheduleJob.school_id == job.school_id,
        )
        .values(event_sequence=ScheduleJob.event_sequence + 1)
        .returning(ScheduleJob.event_sequence)
    )
    if sequence is None:
        raise DomainError("schedule.job_not_found", "排课任务不存在", status=404)
    job.event_sequence = int(sequence)
    db.add(
        JobEvent(
            school_id=job.school_id,
            job_id=job.id,
            event_type=event_type,
            sequence=int(sequence),
            payload=payload,
        )
    )


def create_snapshot(db: Session, plan: SchedulePlan) -> ScheduleSnapshot:
    grades = set(plan.scope.get("grades", []))
    class_names = (
        set(plan.scope.get("class_names", [])) if plan.scope.get("type") == "class" else set()
    )
    readiness = calculate_readiness(
        db,
        plan.school_id,
        plan.term_id,
        grade_scope=grades or None,
    )
    if not readiness["can_schedule"]:
        raise DomainError(
            "schedule.precheck_failed",
            "排课前检查未通过",
            status=409,
            detail="请先修复所有必须修复的问题。",
            related_entities=readiness["issues"],
        )
    term = db.scalar(
        select(Term).where(
            Term.id == plan.term_id,
            Term.school_id == plan.school_id,
        )
    )
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    schedule_config = published_config(db, plan.school_id, plan.term_id)
    if schedule_config is None:
        raise DomainError(
            "schedule_config.unpublished",
            "请先在排课数据中发布本学期作息",
            status=409,
        )
    configured_slots, periods = assigned_periods(db, schedule_config)
    subjects = {
        item.id: item
        for item in db.scalars(select(Subject).where(Subject.school_id == plan.school_id))
    }
    priority_scheme = ensure_priority_scheme(db, plan.school_id)
    admin_class_ids: set[str] = set()
    if grades:
        admin_class_ids = set(
            db.scalars(
                select(AdminClass.id).where(
                    AdminClass.school_id == plan.school_id,
                    AdminClass.term_id == plan.term_id,
                    AdminClass.grade.in_(grades),
                )
            )
        )
    requirements_query = select(CourseRequirement).where(
        CourseRequirement.school_id == plan.school_id,
        CourseRequirement.term_id == plan.term_id,
    )
    requirements = list(db.scalars(requirements_query))
    if grades:
        teaching_class_ids = set(
            db.scalars(
                select(TeachingClass.id).where(
                    TeachingClass.school_id == plan.school_id,
                    TeachingClass.term_id == plan.term_id,
                    TeachingClass.grade.in_(grades),
                )
            )
        )
        requirements = [
            item
            for item in requirements
            if (item.target_type == "admin_class" and item.target_id in admin_class_ids)
            or (item.target_type == "teaching_class" and item.target_id in teaching_class_ids)
        ]
    if class_names:
        selected_admin_ids = set(
            db.scalars(
                select(AdminClass.id).where(
                    AdminClass.school_id == plan.school_id,
                    AdminClass.term_id == plan.term_id,
                    AdminClass.name.in_(class_names),
                )
            )
        )
        selected_teaching_ids = set(
            db.scalars(
                select(TeachingClass.id).where(
                    TeachingClass.school_id == plan.school_id,
                    TeachingClass.term_id == plan.term_id,
                    TeachingClass.name.in_(class_names),
                )
            )
        )
        requirements = [
            item
            for item in requirements
            if (item.target_type == "admin_class" and item.target_id in selected_admin_ids)
            or (item.target_type == "teaching_class" and item.target_id in selected_teaching_ids)
        ]
    course_loads: dict[str, int] = defaultdict(int)
    for requirement in requirements:
        subject = subjects[requirement.subject_id]
        tier = requirement.importance_tier or subject.importance_tier
        course_loads[tier] += requirement.weekly_lessons
    tier_weights = {str(t["code"]): max(1, int(t.get("weight", 1))) for t in priority_scheme.tiers}
    tier_ranks = {str(t["code"]): int(t.get("rank", 999)) for t in priority_scheme.tiers}
    teachers = {
        item.id: item
        for item in db.scalars(select(Teacher).where(Teacher.school_id == plan.school_id))
    }
    rooms = {
        item.id: item for item in db.scalars(select(Room).where(Room.school_id == plan.school_id))
    }
    admin_targets = list(
        db.execute(
            select(
                AdminClass.id, AdminClass.grade, AdminClass.name, AdminClass.student_count
            ).where(
                AdminClass.school_id == plan.school_id,
                AdminClass.term_id == plan.term_id,
            )
        )
    )
    targets = {class_id: (grade, name) for class_id, grade, name, _ in admin_targets}
    declared_class_sizes = {class_id: count for class_id, _, _, count in admin_targets}
    targets.update(
        {
            class_id: (grade, name)
            for class_id, grade, name in db.execute(
                select(TeachingClass.id, TeachingClass.grade, TeachingClass.name).where(
                    TeachingClass.school_id == plan.school_id,
                    TeachingClass.term_id == plan.term_id,
                )
            )
        }
    )
    memberships: dict[str, list[str]] = defaultdict(list)
    for teaching_class_id, student_id in db.execute(
        select(
            TeachingClassMembership.teaching_class_id,
            TeachingClassMembership.student_id,
        ).where(TeachingClassMembership.school_id == plan.school_id)
    ):
        memberships[teaching_class_id].append(student_id)
    admin_students: dict[str, list[str]] = defaultdict(list)
    for admin_class_id, student_id in db.execute(
        select(Student.admin_class_id, Student.id).where(Student.school_id == plan.school_id)
    ):
        admin_students[admin_class_id].append(student_id)

    effective_from = plan.effective_from or term.starts_on
    effective_to = plan.effective_to or term.ends_on
    rules = list(
        db.scalars(
            select(RuleRecord).where(
                RuleRecord.school_id == plan.school_id,
                RuleRecord.term_id == plan.term_id,
                RuleRecord.enabled.is_(True),
                or_(
                    RuleRecord.effective_from.is_(None),
                    RuleRecord.effective_from <= effective_to,
                ),
                or_(
                    RuleRecord.effective_to.is_(None),
                    RuleRecord.effective_to >= effective_from,
                ),
            )
        )
    )
    from backend.services.preference_overrides import override_rules

    rules = override_rules(db, plan, rules)
    payload: dict[str, Any] = {
        "term": {
            "id": term.id,
            "teaching_days": term.teaching_days,
            "schedule_config_id": schedule_config.id,
            "schedule_config_revision": schedule_config.revision,
            "effective_from": effective_from.isoformat(),
            "effective_to": effective_to.isoformat(),
        },
        "periods": [
            {
                "id": period.id,
                "profile_key": period.profile_key,
                "sequence": period.sequence,
                "segment": period.segment,
                "start_mode": period.start_mode,
                "can_chain_next": period.can_chain_next,
            }
            for period in periods
        ],
        "slots": configured_slots,
        "priority_tiers": priority_scheme.tiers,
        "requirements": [],
        "rules": [
            {
                "id": rule.id,
                "rule_type": rule.rule_type,
                "schema_version": rule.schema_version,
                "scope": rule.scope,
                "hardness": rule.hardness,
                "weight_level": rule.weight_level,
                "parameters": rule.parameters,
                "enabled": rule.enabled,
                "effective_from": (
                    rule.effective_from.isoformat() if rule.effective_from else None
                ),
                "effective_to": rule.effective_to.isoformat() if rule.effective_to else None,
            }
            for rule in rules
        ],
        "activities": [
            {
                "id": rule.id,
                "name": str(rule.parameters.get("name") or "固定活动"),
                "slots": [str(item) for item in rule.parameters.get("slots", [])],
                "display_mode": str(rule.parameters.get("display_mode") or "visible"),
                "scope": rule.scope,
                "teacher_names": list(rule.parameters.get("teacher_names", [])),
                "room_names": list(rule.parameters.get("room_names", [])),
            }
            for rule in rules
            if rule.rule_type == "fixed_activity"
        ],
        "profile": plan.profile,
        "base_version_id": plan.base_version_id,
        "base_revision": getattr(plan, "base_revision", None),
        "preservation_mode": getattr(plan, "preservation_mode", None),
    }
    preservation_mode = getattr(plan, "preservation_mode", None)
    if preservation_mode not in {None, "manual_and_locked", "locked_only", "none"}:
        raise DomainError("schedule.preservation_mode_invalid", "课表保留模式无效", status=422)
    is_local_scope = plan.scope.get("type") == "local"
    base_version = None
    if plan.base_version_id:
        base_version = db.scalar(
            select(ScheduleVersion).where(
                ScheduleVersion.id == plan.base_version_id,
                ScheduleVersion.school_id == plan.school_id,
                ScheduleVersion.term_id == plan.term_id,
            )
        )
        if base_version is None and (
            getattr(plan, "base_revision", None) is not None or preservation_mode is not None
        ):
            raise DomainError(
                "schedule.base_version_stale",
                "基础课表不存在或已变化，请重新检查后再排课",
                status=409,
            )
        expected_revision = getattr(plan, "base_revision", None)
        if base_version is not None and expected_revision is not None:
            if base_version.revision != expected_revision:
                raise DomainError(
                    "schedule.base_revision_conflict",
                    "基础课表已变化，请重新检查后再排课",
                    status=409,
                    detail=(
                        f"计划基于修订 {expected_revision}，当前基础课表为"
                        f"修订 {base_version.revision}。"
                    ),
                )
    # A local replan is anchored to the input that produced its base version.
    # The current term may since have gained requirements outside that input
    # scope; adding those here would silently turn a class replan into a much
    # larger solve, with no base entries to preserve for the newly-added work.
    # Keep the original snapshot's demand set (plus any requirements represented
    # by later edits to the base version) as the local plan's upper bound.
    if is_local_scope and base_version is not None and base_version.snapshot_id:
        base_snapshot = db.scalar(
            select(ScheduleSnapshot).where(
                ScheduleSnapshot.id == base_version.snapshot_id,
                ScheduleSnapshot.school_id == plan.school_id,
                ScheduleSnapshot.term_id == plan.term_id,
            )
        )
        if base_snapshot is not None:
            base_snapshot_requirement_ids = {
                str(item.get("id"))
                for item in (base_snapshot.payload or {}).get("requirements", [])
                if isinstance(item, dict) and item.get("id")
            }
            base_entry_requirement_ids = set(
                db.scalars(
                    select(ScheduleEntry.requirement_id).where(
                        ScheduleEntry.version_id == base_version.id,
                        ScheduleEntry.school_id == plan.school_id,
                    )
                )
            )
            inherited_requirement_ids = base_snapshot_requirement_ids | base_entry_requirement_ids
            requirements = [
                requirement
                for requirement in requirements
                if requirement.id in inherited_requirement_ids
            ]
            course_loads.clear()
            for requirement in requirements:
                subject = subjects[requirement.subject_id]
                tier = requirement.importance_tier or subject.importance_tier
                course_loads[tier] += requirement.weekly_lessons
    base_locked_slots: dict[str, list[str]] = {}
    base_preferred_slots: dict[str, list[str]] = {}
    base_resource_overrides: dict[str, dict[str, dict[str, Any]]] = {}
    base_allowed_slot_starts: dict[str, dict[str, list[str]]] = {}
    local_affected_requirements: set[str] | None = None
    should_read_base_entries = base_version is not None and (
        is_local_scope or preservation_mode is not None or plan.preserve_locked
    )
    if should_read_base_entries:
        assert base_version is not None
        base_entries = list(
            db.scalars(
                select(ScheduleEntry).where(
                    ScheduleEntry.version_id == base_version.id,
                    ScheduleEntry.school_id == plan.school_id,
                )
            )
        )
        base_period_ids = {entry.period_id for entry in base_entries}
        period_sequence = {
            period.id: period.sequence
            for period in db.scalars(
                select(Period).where(
                    Period.school_id == plan.school_id,
                    Period.id.in_(base_period_ids),
                )
            )
        }
        if is_local_scope:
            scope = plan.scope.get("scope")
            object_id = str(plan.scope.get("object_id", ""))
            seeds = local_scope_entries(base_entries, str(scope), object_id)
            if not seeds:
                raise DomainError(
                    "schedule.local_scope_empty",
                    "所选局部重排范围没有可调整课程",
                    status=409,
                )
            affected, _ = expand_local_scope(base_entries, seeds)
            local_affected_requirements = {entry.requirement_id for entry in affected}

        grouped_entries: dict[str, list[ScheduleEntry]] = defaultdict(list)
        for entry in base_entries:
            grouped_entries[entry.requirement_id].append(entry)
        slot_identities = [
            (str(item["key"]), int(item["day"]), str(item["id"])) for item in configured_slots
        ]
        for requirement_id, entries in grouped_entries.items():
            ordered = sorted(entries, key=lambda item: item.occurrence)
            locked_slot_values: list[str] = []
            resource_overrides: dict[str, dict[str, Any]] = {}
            manual_start_filters: dict[str, list[str]] = {}
            for entry in ordered:
                occurrence_key = str(entry.occurrence)
                outside_local_scope = (
                    is_local_scope
                    and local_affected_requirements is not None
                    and requirement_id not in local_affected_requirements
                )
                manual_fields = {
                    str(value)
                    for value in (entry.notes or {}).get("manual_fields", [])
                    if isinstance(value, str)
                }
                preserve_locked = entry.locked and preservation_mode in {
                    "manual_and_locked",
                    "locked_only",
                }
                legacy_locked = preservation_mode is None and plan.preserve_locked and entry.locked
                lock_slot = outside_local_scope or preserve_locked or legacy_locked
                # A manual edit marks the occurrence as human-owned for this
                # preservation mode. Keep the full placement and resources
                # together; manual_fields remains field-level provenance for
                # undo and for pruning markers after a later AI move.
                preserve_manual = preservation_mode == "manual_and_locked" and bool(manual_fields)
                preserve_day = preserve_manual
                preserve_period = preserve_manual
                lock_slot = lock_slot or preserve_manual
                if lock_slot:
                    sequence = period_sequence.get(entry.period_id)
                    if sequence is None:
                        raise DomainError(
                            "schedule.base_period_missing",
                            "基础课表使用的节次已不存在",
                            status=409,
                        )
                    locked_slot_values.append(f"{entry.day}:{sequence}")
                else:
                    locked_slot_values.append("")

                if lock_slot and preservation_mode is not None:
                    manual_start_filters[occurrence_key] = [
                        key
                        for key, day, period_id in slot_identities
                        if day == entry.day and period_id == entry.period_id
                    ]
                elif preserve_day or preserve_period:
                    manual_start_filters[occurrence_key] = [
                        key
                        for key, day, period_id in slot_identities
                        if (not preserve_day or day == entry.day)
                        and (not preserve_period or period_id == entry.period_id)
                    ]

                legacy_local_locked = legacy_locked and is_local_scope
                lock_teacher = (
                    outside_local_scope or preserve_locked or legacy_local_locked or preserve_manual
                )
                lock_room = (
                    outside_local_scope or preserve_locked or legacy_local_locked or preserve_manual
                )
                if preserve_manual:
                    lock_teacher = lock_teacher or "teacher_id" in manual_fields
                    lock_room = lock_room or "room_id" in manual_fields
                # Legacy local replans historically keep the resources of
                # locked occurrences and of every occurrence outside the scope.
                if (
                    preservation_mode is None
                    and is_local_scope
                    and plan.preserve_locked
                    and entry.locked
                ):
                    lock_teacher = lock_room = True
                if lock_teacher or lock_room:
                    resource_overrides[occurrence_key] = {
                        "teacher_id": entry.teacher_id if lock_teacher else None,
                        "room_id": entry.room_id if lock_room else None,
                        "lock_teacher": lock_teacher,
                        "lock_room": lock_room,
                    }

            if any(locked_slot_values):
                base_locked_slots[requirement_id] = locked_slot_values
            if resource_overrides:
                base_resource_overrides[requirement_id] = resource_overrides
            if manual_start_filters:
                base_allowed_slot_starts[requirement_id] = manual_start_filters

            if preservation_mode is None and plan.preserve_locked and not is_local_scope:
                base_preferred_slots[requirement_id] = [
                    f"{entry.day}:{period_sequence[entry.period_id]}"
                    for entry in ordered
                    if entry.period_id in period_sequence
                ]
    all_slot_keys = {str(item["key"]) for item in configured_slots}
    slot_data_by_key = {str(item["key"]): item for item in configured_slots}
    for requirement in requirements:
        teacher = teachers[requirement.teacher_id]
        room = rooms.get(requirement.room_id) if requirement.room_id else None
        subject = subjects[requirement.subject_id]
        options = requirement.resource_options or {}
        unavailable = set() if options.get("teacher_ids") else set(teacher.unavailable_slots)
        if room and not options.get("room_ids"):
            unavailable.update(room.unavailable_slots)
        rule_locked_slots: dict[int, str] = {}
        locked_sources: dict[int, dict[str, Any]] = {}
        blocked_sources: list[dict[str, Any]] = []
        for resource in (teacher, room):
            if resource is None:
                continue
            kind = "teacher" if isinstance(resource, Teacher) else "room"
            if resource.unavailable_slots and not options.get(f"{kind}_ids"):
                blocked_sources.append(
                    {
                        "type": kind,
                        "id": resource.id,
                        "label": resource.name,
                        "slots": list(resource.unavailable_slots),
                    }
                )
        applicable_rule_ids: list[str] = []
        session_pattern: dict[str, int] | None = None
        for rule in rules:
            scope = rule.scope
            requirement_grade = targets.get(requirement.target_id, (None, None))[0]
            scoped_grade = scope.get("grade") or (
                scope.get("value") if scope.get("type") == "grade" else None
            )
            matches_scope = (
                scope.get("type") == "all"
                or (scope.get("type") == "grade" and scoped_grade == requirement_grade)
                or requirement.id in scope.get("requirement_ids", [])
                or requirement.teacher_id in scope.get("teacher_ids", [])
                or requirement.target_id in scope.get("target_ids", [])
                or (
                    scope.get("type") == "teacher_group"
                    and scope.get("subject_code") == teacher.subject_code
                    and (not scope.get("grade") or scope.get("grade") in teacher.grade_ids)
                )
                or (scope.get("type") == "activity" and scope.get("value") in {"全校", "all"})
            )
            matches = matches_scope and (not scoped_grade or scoped_grade == requirement_grade)
            if not matches:
                continue
            applicable_rule_ids.append(rule.id)
            if rule.rule_type == "consecutive" and rule.hardness == "hard":
                if "block_length" in rule.parameters:
                    session_pattern = {
                        "block_length": int(rule.parameters["block_length"]),
                        "block_occurrences_per_week": int(
                            rule.parameters["block_occurrences_per_week"]
                        ),
                        "single_occurrences_per_week": int(
                            rule.parameters["single_occurrences_per_week"]
                        ),
                    }
                else:
                    block_length = int(rule.parameters.get("duration", 2))
                    session_pattern = {
                        "block_length": block_length,
                        "block_occurrences_per_week": 1,
                        "single_occurrences_per_week": max(
                            0, requirement.weekly_lessons - block_length
                        ),
                    }
            if rule.hardness == "hard" and rule.rule_type in {
                "resource_unavailable",
                "fixed_activity",
            }:
                blocked = [str(item) for item in rule.parameters.get("slots", [])]
                unavailable.update(blocked)
                blocked_sources.append(
                    {
                        "type": "rule",
                        "id": rule.id,
                        "rule_type": rule.rule_type,
                        "slots": blocked,
                    }
                )
            if (
                rule.hardness == "hard"
                and rule.rule_type == "fixed_time"
                and scope.get("type") == "activity"
            ):
                blocked_slot = str(rule.parameters.get("slot", ""))
                unavailable.add(blocked_slot)
                blocked_sources.append(
                    {
                        "type": "rule",
                        "id": rule.id,
                        "rule_type": rule.rule_type,
                        "slots": [blocked_slot],
                    }
                )
            elif rule.hardness == "hard" and rule.rule_type == "fixed_time":
                fixed_slot = rule.parameters.get("slot")
                if fixed_slot:
                    occurrence = int(rule.parameters.get("occurrence", 0))
                    if occurrence in rule_locked_slots and rule_locked_slots[occurrence] != str(
                        fixed_slot
                    ):
                        raise DomainError("rule.fixed_conflict", "同一次课存在不同固定时间")
                    rule_locked_slots[occurrence] = str(fixed_slot)
                    locked_sources[occurrence] = {
                        "type": "rule",
                        "id": rule.id,
                        "rule_type": rule.rule_type,
                        "slot": str(fixed_slot),
                    }
        time_preferences = dict(subject.time_preferences or {})
        time_preferences.update(requirement.time_preferences or {})
        for band_id, preference in time_preferences.items():
            policy = preference.get("policy") if isinstance(preference, dict) else preference
            if policy != "forbidden":
                continue
            unavailable.update(
                key
                for key, slot in slot_data_by_key.items()
                if str(band_id) in slot.get("time_band_ids", [])
            )

        def start_is_available(
            slot_key: str,
            blocked_slots: set[str] = unavailable,
        ) -> bool:
            return slot_key not in blocked_slots

        allowed = sorted(
            slot_key
            for slot_key in all_slot_keys
            if slot_key not in unavailable and start_is_available(slot_key)
        )
        student_ids = (
            memberships[requirement.target_id]
            if requirement.target_type == "teaching_class"
            else admin_students[requirement.target_id]
        )
        payload["requirements"].append(
            {
                "id": requirement.id,
                "target_type": requirement.target_type,
                "subject_code": subject.code,
                "target_id": requirement.target_id,
                "teacher_id": requirement.teacher_id,
                "room_id": requirement.room_id,
                "weekly_lessons": requirement.weekly_lessons,
                "duration": requirement.duration,
                "session_pattern": session_pattern,
                "walking_group_id": requirement.walking_group_id,
                "student_ids": student_ids,
                "declared_student_count": (
                    declared_class_sizes.get(requirement.target_id)
                    if requirement.target_type == "admin_class"
                    else None
                ),
                "resource_options": options,
                "resource_unavailable": [
                    ("teacher", resource_id, teachers[resource_id].unavailable_slots)
                    for resource_id in options.get("teacher_ids", [])
                    if resource_id in teachers
                ]
                + [
                    ("room", resource_id, rooms[resource_id].unavailable_slots)
                    for resource_id in options.get("room_ids", [])
                    if resource_id in rooms
                ],
                "allowed_slots": allowed,
                "diagnostic_label": f"{targets.get(requirement.target_id, ('', '班级'))[1]} · "
                f"{subject.name}",
                "blocked_sources": blocked_sources,
                "locked_sources": (
                    {
                        str(i): {
                            "type": "schedule_version",
                            "id": plan.base_version_id,
                            "slot": slot,
                        }
                        for i, slot in enumerate(base_locked_slots[requirement.id])
                        if slot
                    }
                    if requirement.id in base_locked_slots
                    else {str(i): source for i, source in locked_sources.items()}
                    if rule_locked_slots
                    else {
                        str(i): {"type": "requirement", "id": requirement.id, "slot": slot}
                        for i, slot in enumerate(requirement.locked_slots)
                        if slot
                    }
                ),
                "locked_slots": base_locked_slots.get(
                    requirement.id,
                    [rule_locked_slots.get(i, "") for i in range(max(rule_locked_slots) + 1)]
                    if rule_locked_slots
                    else requirement.locked_slots,
                ),
                "resource_overrides": base_resource_overrides.get(requirement.id, {}),
                "allowed_slot_starts": base_allowed_slot_starts.get(requirement.id, {}),
                "preferred_slots": base_preferred_slots.get(requirement.id, []),
                "applicable_rule_ids": applicable_rule_ids,
                "importance_tier": requirement.importance_tier or subject.importance_tier,
                "importance_rank": tier_ranks.get(
                    requirement.importance_tier or subject.importance_tier, 999
                ),
                "importance_weight": tier_weights.get(
                    requirement.importance_tier or subject.importance_tier, 1
                ),
                "time_preferences": time_preferences,
            }
        )
    payload["teacher_capacities"] = [
        (t.id, t.weekly_capacity) for t in teachers.values() if t.weekly_capacity > 0
    ]
    # Limits carried on the teacher record. A blank value means "no limit", so
    # rosters imported before these columns existed keep behaving as before.
    payload["teacher_daily_maximums"] = [
        (t.id, t.max_daily_periods) for t in teachers.values() if t.max_daily_periods
    ]
    payload["teacher_consecutive_maximums"] = [
        (t.id, t.max_consecutive_periods) for t in teachers.values() if t.max_consecutive_periods
    ]
    payload["teacher_double_period_forbidden"] = [
        t.id for t in teachers.values() if not t.allow_double_period
    ]
    payload["teacher_preferred_slots"] = [
        (t.id, list(t.preferred_slots)) for t in teachers.values() if t.preferred_slots
    ]
    payload["automatic_grouping"] = any(
        (r.resource_options or {}).get("automatic_grouping", False) for r in requirements
    )
    payload["time_limit_seconds"] = 1800
    from backend.services.preference_overrides import apply_preference_overrides

    apply_preference_overrides(db, plan, payload)
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    snapshot = ScheduleSnapshot(
        school_id=plan.school_id,
        plan_id=plan.id,
        term_id=plan.term_id,
        data_version=max(
            [
                item.revision
                for item in requirements + list(teachers.values()) + list(subjects.values())
            ]
            + [schedule_config.revision, priority_scheme.revision]
            or [1]
        ),
        rule_version=max([item.revision for item in rules] or [1]),
        input_hash=hashlib.sha256(serialized).hexdigest(),
        payload=payload,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def lesson_durations(requirement: dict[str, Any]) -> list[int]:
    weekly = int(requirement["weekly_lessons"])
    duration = int(requirement.get("duration", 1))
    if weekly < 1 or duration < 1 or weekly % duration:
        raise DomainError("course.lesson_pattern", "周总课时必须是单次时长的正整数倍")
    return [duration] * (weekly // duration)


def _solver_input(snapshot: ScheduleSnapshot) -> SolverInput:
    payload = snapshot.payload
    slots: list[Slot] = []
    slot_by_key: dict[str, int] = {}
    configured_slots = payload.get("slots")
    if configured_slots:
        for item in configured_slots:
            slot_by_key[str(item["key"])] = len(slots)
            slots.append(
                Slot(
                    day=int(item["day"]),
                    period_id=str(item["id"]),
                    sequence=int(item["sequence"]),
                    profile_key=str(item.get("profile_key", "legacy")),
                    segment=str(item.get("segment", "morning")),
                    start_mode=str(item.get("start_mode", "any")),
                    can_chain_next=bool(item.get("can_chain_next", True)),
                    time_band_ids=frozenset(str(value) for value in item.get("time_band_ids", [])),
                )
            )
    else:
        periods = payload["periods"]
        for day in payload["term"]["teaching_days"]:
            for period in periods:
                slot_by_key[f"{day}:{period['sequence']}"] = len(slots)
                slots.append(Slot(day=day, period_id=period["id"], sequence=period["sequence"]))
    slot_by_day_sequence = {(slot.day, slot.sequence): index for index, slot in enumerate(slots)}
    demands: list[SessionDemand] = []
    for requirement in payload["requirements"]:
        allowed_indexes = tuple(
            slot_by_key[key] for key in requirement["allowed_slots"] if key in slot_by_key
        )
        pattern = requirement.get("session_pattern")
        durations = (
            [int(pattern["block_length"])] * int(pattern["block_occurrences_per_week"])
            + [1] * int(pattern["single_occurrences_per_week"])
            if pattern
            else lesson_durations(requirement)
        )
        if sum(durations) != int(requirement["weekly_lessons"]):
            raise DomainError("course.lesson_pattern", "连堂组合与周总课时不一致")
        preferences: list[tuple[str, str, int]] = []
        for band_id, value in requirement.get("time_preferences", {}).items():
            if isinstance(value, dict):
                preferences.append(
                    (
                        str(band_id),
                        str(value.get("policy", "neutral")),
                        int(value.get("priority", 5)),
                    )
                )
            else:
                preferences.append((str(band_id), str(value), 5))
        for occurrence, duration in enumerate(durations):
            occurrence_allowed_indexes = allowed_indexes
            allowed_slot_starts = requirement.get("allowed_slot_starts", {}).get(str(occurrence))
            if allowed_slot_starts is not None:
                permitted_starts = {
                    slot_by_key[key] for key in allowed_slot_starts if key in slot_by_key
                }
                occurrence_allowed_indexes = tuple(
                    index for index in allowed_indexes if index in permitted_starts
                )
            duration_allowed_indexes = tuple(
                start_index
                for start_index in occurrence_allowed_indexes
                if all(
                    (
                        covered_index := slot_by_day_sequence.get(
                            (
                                slots[start_index].day,
                                slots[start_index].sequence + offset,
                            )
                        )
                    )
                    is not None
                    and covered_index in allowed_indexes
                    for offset in range(duration)
                )
            )
            locked_slot = (
                requirement["locked_slots"][occurrence]
                if occurrence < len(requirement["locked_slots"])
                else None
            )
            resource_override = requirement.get("resource_overrides", {}).get(str(occurrence))
            has_field_locks = resource_override is not None and (
                "lock_teacher" in resource_override or "lock_room" in resource_override
            )
            lock_teacher = (
                bool(resource_override.get("lock_teacher"))
                if has_field_locks
                else resource_override is not None
            )
            lock_room = (
                bool(resource_override.get("lock_room"))
                if has_field_locks
                else resource_override is not None
            )
            teacher_id = str(
                resource_override.get("teacher_id")
                if lock_teacher and resource_override.get("teacher_id")
                else requirement["teacher_id"]
            )
            room_id = resource_override.get("room_id") if lock_room else requirement["room_id"]
            candidate_teacher_ids = (
                (teacher_id,)
                if lock_teacher
                else tuple(requirement.get("resource_options", {}).get("teacher_ids", []))
            )
            candidate_room_ids = (
                (room_id,)
                if lock_room and room_id
                else ()
                if lock_room
                else tuple(requirement.get("resource_options", {}).get("room_ids", []))
            )
            demands.append(
                SessionDemand(
                    id=f"{requirement['id']}:{occurrence}",
                    requirement_id=requirement["id"],
                    occurrence=occurrence,
                    teacher_id=teacher_id,
                    target_type=requirement["target_type"],
                    target_id=requirement["target_id"],
                    student_ids=frozenset(requirement["student_ids"]),
                    room_id=room_id,
                    room_type=None,
                    duration=duration,
                    walking_group_id=requirement["walking_group_id"],
                    allowed_slot_indexes=duration_allowed_indexes,
                    locked_slot_index=slot_by_key.get(locked_slot) if locked_slot else None,
                    preferred_slot_index=(
                        slot_by_key.get(requirement["preferred_slots"][occurrence])
                        if occurrence < len(requirement.get("preferred_slots", []))
                        else None
                    ),
                    rule_ids=frozenset(requirement.get("applicable_rule_ids", [])),
                    candidate_teacher_ids=candidate_teacher_ids,
                    candidate_room_ids=candidate_room_ids,
                    resource_unavailable=tuple(
                        (
                            kind,
                            resource_id,
                            tuple(slot_by_key[k] for k in blocked if k in slot_by_key),
                        )
                        for kind, resource_id, blocked in requirement.get(
                            "resource_unavailable", []
                        )
                    ),
                    importance_rank=int(requirement.get("importance_rank", 1)),
                    available_slot_indexes=allowed_indexes,
                    importance_weight=int(requirement.get("importance_weight", 1)),
                    time_preferences=tuple(preferences),
                    diagnostic_sources=tuple(requirement.get("blocked_sources", []))
                    + tuple(
                        filter(None, [requirement.get("locked_sources", {}).get(str(occurrence))])
                    ),
                )
            )
    rules = tuple(
        RuleDefinition(
            id=rule["id"],
            rule_type=rule["rule_type"],
            schema_version=rule["schema_version"],
            scope=rule["scope"],
            hardness=rule["hardness"],
            weight_level=rule["weight_level"],
            parameters=rule["parameters"],
            enabled=rule["enabled"],
        )
        for rule in payload["rules"]
    )
    return SolverInput(
        slots=tuple(slots),
        demands=tuple(demands),
        rules=rules,
        time_limit_seconds=float(payload.get("time_limit_seconds", 1800)),
        num_workers=get_settings().solver_num_workers,
        teacher_capacities=tuple(
            (str(t), int(n)) for t, n in payload.get("teacher_capacities", [])
        ),
        teacher_daily_maximums=tuple(
            (str(t), int(n)) for t, n in payload.get("teacher_daily_maximums", [])
        ),
        teacher_consecutive_maximums=tuple(
            (str(t), int(n)) for t, n in payload.get("teacher_consecutive_maximums", [])
        ),
        teacher_double_period_forbidden=tuple(
            str(t) for t in payload.get("teacher_double_period_forbidden", [])
        ),
        teacher_preferred_slots=tuple(
            (str(t), tuple(str(key) for key in keys))
            for t, keys in payload.get("teacher_preferred_slots", [])
        ),
    )


def _execute_schedule_job(
    job_id: str,
    school_id: str | None = None,
    *,
    initial_slot_hints: dict[str, int] | None = None,
    stop_after_first_feasible: bool = False,
    clear_objective_for_first_feasible: bool = False,
) -> None:
    with SessionLocal() as db:
        if school_id and db.bind is not None and db.bind.dialect.name == "postgresql":
            set_tenant(db, school_id)
        job = db.get(ScheduleJob, job_id)
        if job is None:
            return
        job.status = "running"
        job.error = None
        job.stage = "加载排课数据"
        job.progress = 10
        snapshot = db.get(ScheduleSnapshot, job.snapshot_id)
        if snapshot is None:
            job.status = "failed"
            job.error = {"code": "snapshot.missing", "title": "排课快照不存在"}
            db.commit()
            return
        add_job_event(db, job, "job.stage_changed", {"stage": job.stage, "progress": 10})
        db.commit()

        def progress(stage: str, percentage: int, score: int, feasible: bool) -> None:
            current = db.get(ScheduleJob, job_id)
            if current is None:
                return
            current.stage = stage
            current.progress = percentage
            current.score = score
            was_feasible = current.feasible
            current.feasible = feasible
            add_job_event(
                db,
                current,
                "job.feasible_found" if feasible and not was_feasible else "job.progress",
                {
                    "stage": stage,
                    "progress": percentage,
                    "score": score,
                    "feasible": feasible,
                },
            )
            db.commit()

        def cancelled() -> bool:
            with SessionLocal() as cancel_db:
                if (
                    school_id
                    and cancel_db.bind is not None
                    and cancel_db.bind.dialect.name == "postgresql"
                ):
                    set_tenant(cancel_db, school_id)
                current = cancel_db.get(ScheduleJob, job_id)
                return current is None or current.cancel_requested

        from backend.solver.cp_sat import CpSatSolver

        solver_input = _solver_input(snapshot)
        solution = CpSatSolver(
            initial_slot_hints=initial_slot_hints,
            stop_after_first_feasible=stop_after_first_feasible,
            clear_objective_for_first_feasible=clear_objective_for_first_feasible,
        ).solve(solver_input, progress=progress, cancelled=cancelled)
        db.expire_all()
        job = db.get(ScheduleJob, job_id)
        if job is None:
            return
        if solution.status == "cancelled":
            job.status = "cancelled"
            job.stage = "任务已取消"
            add_job_event(db, job, "job.cancelled", {"progress": job.progress})
            db.commit()
            return
        if not solution.complete:
            job.status = "failed"
            job.stage = "未获得完整可行方案"
            result_status = solution.status
            if result_status == "unknown":
                job.stage = "时限内未找到完整可行方案"
            proof_scope = "input_snapshot"
            if solution.status == "infeasible" and snapshot.payload.get("automatic_grouping"):
                # A proof for one generated membership assignment does not prove
                # infeasibility across other valid groupings.
                result_status = "unknown"
                proof_scope = "current_grouping_only"
                job.stage = "当前编班不可排；尚未搜索其他编班，不能判定整体无解"
            labels = {
                str(row["id"]): row["diagnostic_label"]
                for row in snapshot.payload.get("requirements", [])
                if row.get("diagnostic_label")
            }
            job.error = {
                "code": f"schedule.{result_status}",
                "status": result_status,
                "proof_scope": proof_scope,
                "title": job.stage,
                "solver_status": solution.status,
                "metrics": solution.metrics,
                "diagnosis_status": solution.metrics.get("diagnosis_status", "not_identified"),
                "repair_previews": solution.metrics.get("repair_previews", []),
                "failures": [
                    {
                        "code": f.code,
                        "title": f.title,
                        "detail": f.direct_reason,
                        "limitations": list(f.limitations),
                        "remediations": list(f.remediations),
                        "related_entities": [
                            {**entity, "label": labels[entity["id"]]}
                            if entity["type"] == "requirement" and entity["id"] in labels
                            else entity
                            for entity in f.related_entities
                        ],
                    }
                    for f in solution.failures
                ],
            }
            add_job_event(db, job, "job.failed", job.error)
            db.commit()
            return
        conflicts = ScheduleValidator().validate_solution(solver_input, solution.sessions)
        hard_conflicts = [item for item in conflicts if item.level == "hard"]
        state = "draft" if solution.complete and not hard_conflicts else "incomplete_draft"
        plan = db.get(SchedulePlan, job.plan_id)
        base_entries_by_occurrence: dict[tuple[str, int], ScheduleEntry] = {}
        base_version_id = snapshot.payload.get("base_version_id")
        if base_version_id:
            base_entries_by_occurrence = {
                (entry.requirement_id, entry.occurrence): entry
                for entry in db.scalars(
                    select(ScheduleEntry).where(
                        ScheduleEntry.version_id == base_version_id,
                        ScheduleEntry.school_id == job.school_id,
                    )
                )
            }
        version = ScheduleVersion(
            school_id=job.school_id,
            term_id=snapshot.term_id,
            parent_version_id=snapshot.payload.get("base_version_id"),
            snapshot_id=snapshot.id,
            name=f"{plan.name if plan else '排课方案'} · 结果",
            state="editing",
            effective_from=plan.effective_from if plan else None,
            effective_to=plan.effective_to if plan else None,
            quality_score=solution.score,
            incomplete_reasons=[
                {
                    "code": failure.code,
                    "title": failure.title,
                    "direct_reason": failure.direct_reason,
                    "limitations": list(failure.limitations),
                    "remediations": list(failure.remediations),
                    "related_entities": list(failure.related_entities),
                }
                for failure in solution.failures
            ]
            + [
                {
                    "code": conflict.code,
                    "title": "结果独立校验失败",
                    "direct_reason": conflict.message,
                    "limitations": [],
                    "remediations": ["重新运行排课或联系系统管理员"],
                }
                for conflict in hard_conflicts
            ],
            created_by=job.created_by,
        )
        db.add(version)
        db.flush()
        for session in solution.sessions:
            slot = solver_input.slots[session.slot_index]
            base_entry = base_entries_by_occurrence.get(
                (session.demand.requirement_id, session.demand.occurrence)
            )
            notes = inherited_schedule_notes(
                base_entry,
                day=slot.day,
                period_id=slot.period_id,
                teacher_id=session.demand.teacher_id,
                room_id=session.demand.room_id,
            )
            db.add(
                ScheduleEntry(
                    school_id=job.school_id,
                    version_id=version.id,
                    requirement_id=session.demand.requirement_id,
                    occurrence=session.demand.occurrence,
                    day=slot.day,
                    period_id=slot.period_id,
                    teacher_id=session.demand.teacher_id,
                    target_type=session.demand.target_type,
                    target_id=session.demand.target_id,
                    room_id=session.demand.room_id,
                    walking_group_id=session.demand.walking_group_id,
                    duration=session.demand.duration,
                    locked=bool(base_entry.locked) if base_entry is not None else False,
                    notes=notes,
                )
            )
        db.flush()
        from backend.services.timetable import validate_version

        full_validation = validate_version(
            db,
            job.school_id,
            version.id,
            effective_from=version.effective_from,
            effective_to=version.effective_to,
        )
        if full_validation["hard_conflicts"]:
            state = "incomplete_draft"
            version.incomplete_reasons = [
                *version.incomplete_reasons,
                *[
                    {
                        "code": issue["code"],
                        "title": issue["title"],
                        "direct_reason": issue["detail"],
                        "limitations": [],
                        "remediations": issue.get("remediation", []),
                        "related_entities": issue.get("related_entities", []),
                    }
                    for issue in full_validation["issues"]
                    if issue["level"] == "error"
                ],
            ]
        ensure_transition(version.state, state)
        version.state = state
        job.status = "completed"
        job.stage = "排课完成" if state == "draft" else "生成不可发布草稿"
        job.progress = 100
        job.feasible = state == "draft"
        job.score = solution.score
        job.result_version_id = version.id
        add_job_event(
            db,
            job,
            "job.completed",
            {
                "version_id": version.id,
                "state": state,
                "solver_status": solution.status,
                "score": solution.score,
                "hard_conflicts": full_validation["hard_conflicts"],
                "scheduled": len(solution.sessions),
                "solver_metrics": solution.metrics,
                "generated_revision": version.revision,
            },
        )
        from backend.services.soft_strategy import attach_soft_question

        attach_soft_question(db, job.id, version)
        db.commit()


@leased_task(ScheduleJob)
def run_schedule_job(
    job_id: str,
    school_id: str | None = None,
    *,
    execution_round: int | None = None,
    initial_slot_hints: dict[str, int] | None = None,
    stop_after_first_feasible: bool = False,
    clear_objective_for_first_feasible: bool = False,
) -> None:
    """Run a job and persist a terminal failure event before allowing a retry."""
    try:
        _execute_schedule_job(
            job_id,
            school_id,
            initial_slot_hints=initial_slot_hints,
            stop_after_first_feasible=stop_after_first_feasible,
            clear_objective_for_first_feasible=clear_objective_for_first_feasible,
        )
    except Exception as exc:
        logger.exception("schedule_job_failed", extra={"job_id": job_id})
        with SessionLocal() as db:
            if school_id and db.bind is not None and db.bind.dialect.name == "postgresql":
                set_tenant(db, school_id)
            job = db.get(ScheduleJob, job_id)
            if job is not None and job.status != "completed":
                job.status = "failed"
                job.stage = "任务执行失败"
                job.error = {
                    "code": "schedule.worker_error",
                    "title": "排课任务执行失败",
                    "detail": str(exc)[:500],
                }
                add_job_event(
                    db,
                    job,
                    "job.failed",
                    {"code": "schedule.worker_error", "retryable": True},
                )
                db.commit()
        raise
