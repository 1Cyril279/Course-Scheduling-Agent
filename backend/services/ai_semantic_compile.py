from __future__ import annotations

import copy
import hashlib
import re
from collections import defaultdict
from datetime import date
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    AIConversationMessage,
    AIConversionJob,
    CoursePriorityScheme,
    CourseRequirement,
    Room,
    ScheduleConfig,
    Subject,
    Teacher,
    TeachingClass,
    Term,
)
from backend.modules.ai_intake.normalization import normalize_semantic
from backend.modules.ai_intake.semantic import (
    SEMANTIC_SCHEMA_VERSION,
    subject_identity,
)
from backend.modules.imports.normalization import (
    parse_boolean,
    parse_non_negative_int,
    resolve_slots,
    split_list,
)
from backend.modules.rules.domain import RuleDefinition, RuleRegistry
from backend.services.ai_session_confirm import confirm_intake_session
from backend.services.schedule_config import (
    assigned_periods,
    validate_definition,
)
from backend.shared.errors import DomainError

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _class_number(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    if not value or any(character not in {*_CN_DIGITS, "十"} for character in value):
        return None
    if "十" not in value:
        if len(value) == 1:
            return _CN_DIGITS[value]
        return None
    left, right = value.split("十", 1)
    tens = _CN_DIGITS.get(left, 1) if left else 1
    ones = _CN_DIGITS.get(right, 0) if right else 0
    return tens * 10 + ones


def _expand_class_names(values: Any, grade: str) -> list[str]:
    """Expand common Chinese class-list and range forms deterministically."""
    result: list[str] = []
    for raw in values if isinstance(values, list) else []:
        text = re.sub(r"\s+", "", str(raw))
        local_grade_match = re.search(r"(高[一二三123])", text)
        local_grade = local_grade_match.group(1) if local_grade_match else grade
        range_match = re.search(
            r"([0-9零〇一二两三四五六七八九十]+)班"
            r"(?:到|至|[-—~～])(?:高[一二三123])?"
            r"([0-9零〇一二两三四五六七八九十]+)班",
            text,
        )
        if range_match:
            start = _class_number(range_match.group(1))
            end = _class_number(range_match.group(2))
            if start is not None and end is not None and 0 < start <= end <= 99:
                result.extend(f"{local_grade}{number}班" for number in range(start, end + 1))
                continue
        numbers = re.findall(
            r"([0-9零〇一二两三四五六七八九十]+)班",
            re.sub(r"高[一二三123]", "", text),
        )
        if (
            len(numbers) == 1
            and "十" not in numbers[0]
            and not numbers[0].isdigit()
            and len(numbers[0]) > 1
        ):
            numbers = list(numbers[0])
        parsed = [_class_number(number) for number in numbers]
        if parsed and all(number is not None for number in parsed):
            result.extend(f"{local_grade}{number}班" for number in parsed)
        elif text:
            result.append(text)
    return list(dict.fromkeys(result))


def _stable_teacher_no(school_id: str, name: str, subject_code: str) -> str:
    digest = (
        hashlib.sha256(f"{school_id}:{name.strip()}:{subject_code}".encode())
        .hexdigest()[:10]
        .upper()
    )
    return f"AI-T-{digest}"


def compile_semantic(
    db: Session, job: AIConversionJob, draft: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
    from backend.services.business_sources import source_findings

    latest_user = db.scalar(
        select(AIConversationMessage)
        .where(AIConversationMessage.job_id == job.id, AIConversationMessage.role == "user")
        .order_by(AIConversationMessage.created_at.desc())
        .limit(1)
    )
    business_findings = source_findings(draft, latest_user.content if latest_user else "")
    existing_classes: dict[str, Any] = {
        item.name: item
        for item in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == job.school_id,
                AdminClass.term_id == job.term_id,
            )
        )
    }
    teaching_targets = {
        item.name: item
        for item in db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == job.school_id, TeachingClass.term_id == job.term_id
            )
        )
    }
    ambiguous_target_names = set(existing_classes) & set(teaching_targets)
    existing_classes.update(teaching_targets)
    existing_subjects = {
        item.code: item
        for item in db.scalars(select(Subject).where(Subject.school_id == job.school_id))
    }
    subjects_by_id = {item.id: item for item in existing_subjects.values()}
    existing_teachers = list(db.scalars(select(Teacher).where(Teacher.school_id == job.school_id)))
    rooms = list(db.scalars(select(Room).where(Room.school_id == job.school_id)))
    existing_rooms = {item.name: item for item in rooms}
    published = db.scalar(
        select(ScheduleConfig).where(
            ScheduleConfig.school_id == job.school_id,
            ScheduleConfig.term_id == job.term_id,
            ScheduleConfig.state == "published",
        )
    )
    schedule_slots: list[dict[str, Any]] = []
    if published is not None:
        schedule_slots, _ = assigned_periods(db, published)
    requirements = list(
        db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == job.school_id,
                CourseRequirement.term_id == job.term_id,
            )
        )
    )
    existing_requirement: dict[tuple[str, str], CourseRequirement] = {}
    weekly_defaults: dict[tuple[str, str], set[int]] = defaultdict(set)
    for requirement in requirements:
        target = next(
            (item for item in existing_classes.values() if item.id == requirement.target_id),
            None,
        )
        subject = subjects_by_id.get(requirement.subject_id)
        if target and subject:
            existing_requirement[(target.name, subject.code)] = requirement
            weekly_defaults[(target.grade, subject.code)].add(requirement.weekly_lessons)

    for source_finding in business_findings:
        if source_finding.get("code") == "source.scope_ambiguous":
            for entity in source_finding.get("related_entities", []):
                entity["id"] = job.term_id
            continue
        if source_finding.get("code") != "source.weekly_lessons_conflict":
            continue
        for entity in source_finding.get("related_entities", []):
            class_name, _, subject_name = str(entity.get("id") or "").rpartition("/")
            subject_code, _ = subject_identity(subject_name)
            affected = existing_requirement.get((class_name, subject_code))
            if affected:
                entity["id"] = affected.id
            else:
                entity["type"] = "course_reference"

    class_rows: dict[str, dict[str, Any]] = {}
    for group in draft.get("class_groups", []):
        if not isinstance(group, dict):
            continue
        grade = str(group.get("grade") or "").strip()
        for name in _expand_class_names(group.get("class_names"), grade):
            if not name:
                continue
            existing = existing_classes.get(name)
            row = class_rows.setdefault(
                name,
                {
                    "name": name,
                    "grade": grade,
                    "class_type": str(group.get("class_type") or "普通班"),
                    "selections": [],
                    "operation": "reuse" if existing else "create",
                    "existing_id": existing.id if existing else None,
                    "target_type": "teaching_class"
                    if isinstance(existing, TeachingClass)
                    else "admin_class",
                },
            )
            row["selections"] = sorted(
                {
                    *cast(list[str], row["selections"]),
                    *(str(item) for item in group.get("selections") or []),
                }
            )
    known_grades = {str(item["grade"]) for item in class_rows.values() if item.get("grade")}
    default_grade = next(iter(known_grades)) if len(known_grades) == 1 else ""

    subject_rows: dict[str, dict[str, Any]] = {}

    def ensure_subject(name: str) -> tuple[str, str]:
        code, canonical = subject_identity(name)
        existing = existing_subjects.get(code)
        subject_rows.setdefault(
            code,
            {
                "code": code,
                "name": existing.name if existing else canonical,
                "operation": "reuse" if existing else "create",
                "existing_id": existing.id if existing else None,
            },
        )
        return code, canonical

    teacher_rows: dict[tuple[str, str], dict[str, Any]] = {}
    teacher_by_course: dict[tuple[str, str], dict[str, Any]] = {}
    ambiguous_teachers: list[str] = []
    source_by_employee = {
        str(item.get("employee_no") or "").strip(): item
        for item in draft.get("_teacher_source", [])
        if isinstance(item, dict) and str(item.get("employee_no") or "").strip()
    }
    unresolved_teacher_slots: list[str] = []

    def teacher_profile_value(
        assignment: dict[str, Any], source: dict[str, Any], field: str
    ) -> Any:
        for profile in (assignment, source):
            value = profile.get(field)
            if value is not None and value != "" and value != []:
                return value
        return None

    for assignment in draft.get("teacher_assignments", []):
        if not isinstance(assignment, dict):
            continue
        teacher_name = str(assignment.get("teacher_name") or "").strip()
        if not teacher_name:
            continue
        subject_code, _ = ensure_subject(str(assignment.get("subject_name") or ""))
        employee_no = str(assignment.get("employee_no") or "").strip()
        matches = [
            item
            for item in existing_teachers
            if (employee_no and item.employee_no == employee_no)
            or (not employee_no and item.name == teacher_name and item.subject_code == subject_code)
        ]
        existing_teacher = matches[0] if len(matches) == 1 else None
        if len(matches) > 1:
            ambiguous_teachers.append(f"{teacher_name}（{subject_code}）")
        generated = not employee_no and existing_teacher is None and not matches
        employee_no = (
            existing_teacher.employee_no
            if existing_teacher
            else employee_no or _stable_teacher_no(job.school_id, teacher_name, subject_code)
        )
        source = source_by_employee.get(employee_no, {})

        weekly_capacity = (
            assignment.get("weekly_capacity")
            if assignment.get("weekly_capacity") is not None
            else source.get("weekly_capacity")
            if source.get("weekly_capacity") is not None
            else existing_teacher.weekly_capacity
            if existing_teacher
            else None
        )
        unavailable_raw = teacher_profile_value(assignment, source, "unavailable_slots") or (
            existing_teacher.unavailable_slots if existing_teacher else []
        )
        preferred_raw = teacher_profile_value(assignment, source, "preferred_slots") or (
            existing_teacher.preferred_slots if existing_teacher else []
        )
        unavailable_slots: list[str] = []
        preferred_slots: list[str] = []
        if schedule_slots:
            unavailable_resolution = resolve_slots(split_list(unavailable_raw), schedule_slots)
            preferred_resolution = resolve_slots(split_list(preferred_raw), schedule_slots)
            unavailable_slots = unavailable_resolution.keys
            preferred_slots = preferred_resolution.keys
            if existing_teacher is not None:
                # Reusing a verified teacher must not rewrite source attributes
                # merely because a slot has an equivalent period-id spelling.
                for field, resolved in (
                    ("unavailable_slots", unavailable_slots),
                    ("preferred_slots", preferred_slots),
                ):
                    original = list(getattr(existing_teacher, field) or [])
                    if set(resolve_slots(original, schedule_slots).keys) == set(resolved):
                        if field == "unavailable_slots":
                            unavailable_slots = original
                        else:
                            preferred_slots = original
            unresolved_teacher_slots.extend(
                f"{teacher_name}：{value}"
                for value in [
                    *unavailable_resolution.unresolved,
                    *preferred_resolution.unresolved,
                ]
            )
        row = {
            "name": teacher_name,
            "employee_no": employee_no,
            "subject_code": subject_code,
            "grade": str(assignment.get("grade") or source.get("grade") or ""),
            "weekly_capacity": weekly_capacity,
            "declared_weekly_periods": parse_non_negative_int(
                teacher_profile_value(assignment, source, "declared_weekly_periods")
            ),
            "max_daily_periods": parse_non_negative_int(
                teacher_profile_value(assignment, source, "max_daily_periods")
            ),
            "max_consecutive_periods": parse_non_negative_int(
                teacher_profile_value(assignment, source, "max_consecutive_periods")
            ),
            "allow_double_period": (
                parse_boolean(teacher_profile_value(assignment, source, "allow_double_period"))
                if teacher_profile_value(assignment, source, "allow_double_period") is not None
                else existing_teacher.allow_double_period
                if existing_teacher
                else None
            ),
            "unavailable_slots": unavailable_slots,
            "preferred_slots": preferred_slots,
            "teaching_class_refs": split_list(source.get("teaching_class_refs")),
            "source_profile": dict(source),
            "provisional_employee_no": generated,
            "operation": ("reuse" if existing_teacher else "ambiguous" if matches else "create"),
            "existing_id": existing_teacher.id if existing_teacher else None,
        }
        teacher_rows[(teacher_name, subject_code)] = row
        assignment_grade = str(assignment.get("grade") or default_grade)
        for class_name in _expand_class_names(assignment.get("class_names"), assignment_grade):
            teacher_by_course[(class_name, subject_code)] = row

    room_rows: dict[str, dict[str, Any]] = {}
    for raw_room in draft.get("rooms", []):
        if not isinstance(raw_room, dict):
            continue
        name = str(raw_room.get("name") or "").strip()
        if not name:
            continue
        existing_room = existing_rooms.get(name)
        room_rows[name] = {
            "name": name,
            "room_type": str(
                raw_room.get("room_type")
                or (existing_room.room_type if existing_room else "普通教室")
            ),
            "capacity": raw_room.get("capacity")
            if raw_room.get("capacity") is not None
            else (existing_room.capacity if existing_room else None),
            "allows_walking": (
                (existing_room.allows_walking if existing_room else True)
                if raw_room.get("allows_walking") is None
                else bool(raw_room.get("allows_walking"))
            ),
            "unavailable_slots": list(
                raw_room.get("unavailable_slots")
                or (existing_room.unavailable_slots if existing_room else [])
            ),
            "operation": "reuse" if existing_room else "create",
            "existing_id": existing_room.id if existing_room else None,
        }

    pattern_by_course: dict[tuple[str, str], dict[str, Any]] = {}
    for pattern in draft.get("course_patterns", []):
        if not isinstance(pattern, dict):
            continue
        subject_code, canonical = ensure_subject(str(pattern.get("subject_name") or ""))
        for class_name in _expand_class_names(
            pattern.get("class_names"), str(pattern.get("grade") or default_grade)
        ):
            pattern_by_course[(class_name, subject_code)] = {
                **pattern,
                "subject_name": canonical,
                "subject_code": subject_code,
            }
    for class_row in class_rows.values():
        for selection in class_row["selections"]:
            subject_code, canonical = ensure_subject(str(selection))
            pattern_by_course.setdefault(
                (str(class_row["name"]), subject_code),
                {
                    "grade": class_row["grade"],
                    "class_names": [class_row["name"]],
                    "subject_name": canonical,
                    "subject_code": subject_code,
                    "teacher_name": None,
                    "room_name": None,
                    "weekly_lessons": None,
                    "duration": 1,
                },
            )
    for teacher_name, subject_code in teacher_rows:
        for assignment in draft.get("teacher_assignments", []):
            if (
                str(assignment.get("teacher_name") or "").strip() != teacher_name
                or subject_identity(str(assignment.get("subject_name") or ""))[0] != subject_code
            ):
                continue
            assignment_grade = str(assignment.get("grade") or default_grade)
            for class_name in _expand_class_names(assignment.get("class_names"), assignment_grade):
                matched_class_row = class_rows.get(class_name)
                pattern_by_course.setdefault(
                    (class_name, subject_code),
                    {
                        "grade": matched_class_row["grade"] if matched_class_row else "",
                        "class_names": [class_name],
                        "subject_name": subject_rows[subject_code]["name"],
                        "subject_code": subject_code,
                        "teacher_name": teacher_name,
                        "room_name": None,
                        "weekly_lessons": None,
                        "duration": 1,
                    },
                )

    # Constraints and room changes can refer to already imported courses.
    # Reuse those verified relationships instead of demanding another roster.
    referenced = {
        (str(ref.get("class_name") or ""), subject_identity(str(ref.get("subject_name") or ""))[0])
        for rule in draft.get("rule_intents", [])
        for ref in rule.get("course_refs", [])
    }
    selected_names = set((draft.get("schedule_scope") or {}).get("class_names") or class_rows)
    reuse_scope = not pattern_by_course
    reuse_all = reuse_scope and (draft.get("schedule_scope") or {}).get("type") == "all"
    for (class_name, subject_code), requirement in existing_requirement.items():
        if (class_name, subject_code) in referenced or (
            reuse_scope and (reuse_all or class_name in selected_names)
        ):
            target = existing_classes[class_name]
            room = next((item for item in rooms if item.id == requirement.room_id), None)
            ensure_subject(subjects_by_id[requirement.subject_id].name)
            pattern_by_course.setdefault(
                (class_name, subject_code),
                {
                    "grade": target.grade,
                    "subject_name": subjects_by_id[requirement.subject_id].name,
                    "weekly_lessons": requirement.weekly_lessons,
                    "duration": requirement.duration,
                    "room_name": room.name if room else None,
                    "time_preferences": requirement.time_preferences,
                    "importance_tier": requirement.importance_tier,
                },
            )

    course_rows: list[dict[str, Any]] = []
    course_option_findings: list[tuple[str, str, str]] = []
    missing_weekly: list[str] = []
    missing_teachers: list[str] = []
    grouping_codes = {
        subject_identity(k)[0]
        for k in (draft.get("grouping_policy") or {}).get("weekly_lessons", {})
    }
    priority_scheme = db.scalar(
        select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == job.school_id)
    )
    proposed_tiers = (draft.get("course_priority_scheme") or {}).get("tiers")
    tier_codes = {
        str(item.get("code"))
        for item in (proposed_tiers or (priority_scheme.tiers if priority_scheme else []))
    }
    if not tier_codes:
        tier_codes = {"A", "B", "C", "D"}
    band_keys = {
        str(item.get("key"))
        for item in (
            draft.get("schedule_definition") or (published.definition if published else {})
        ).get("time_bands", [])
    }
    for (class_name, subject_code), pattern in sorted(pattern_by_course.items()):
        if subject_code in grouping_codes:
            continue
        matched_class_row = class_rows.get(class_name)
        matched_requirement = existing_requirement.get((class_name, subject_code))
        grade = str(pattern.get("grade") or (matched_class_row or {}).get("grade") or "")
        weekly = pattern.get("weekly_lessons")
        if weekly is None and matched_requirement:
            weekly = matched_requirement.weekly_lessons
        defaults = weekly_defaults.get((grade, subject_code), set())
        if weekly is None and len(defaults) == 1:
            weekly = next(iter(defaults))
        teacher_row = teacher_by_course.get((class_name, subject_code))
        teacher_name = str(pattern.get("teacher_name") or "").strip()
        if not teacher_row and teacher_name:
            teacher_row = teacher_rows.get((teacher_name, subject_code))
        if not teacher_row:
            for candidate_name in pattern.get("candidate_teacher_names") or []:
                teacher_row = teacher_rows.get((str(candidate_name), subject_code))
                if teacher_row:
                    break
                existing_candidate = next(
                    (
                        item
                        for item in existing_teachers
                        if item.name == candidate_name and item.subject_code == subject_code
                    ),
                    None,
                )
                if existing_candidate:
                    teacher_row = {
                        "name": existing_candidate.name,
                        "employee_no": existing_candidate.employee_no,
                        "subject_code": subject_code,
                        "operation": "reuse",
                        "existing_id": existing_candidate.id,
                    }
                    teacher_rows.setdefault((existing_candidate.name, subject_code), teacher_row)
                    break
        if not teacher_row and matched_requirement:
            matched = next(
                (item for item in existing_teachers if item.id == matched_requirement.teacher_id),
                None,
            )
            if matched:
                teacher_row = {
                    "name": matched.name,
                    "employee_no": matched.employee_no,
                    "subject_code": subject_code,
                    "operation": "reuse",
                    "existing_id": matched.id,
                    "provisional_employee_no": False,
                }
        label = f"{class_name}{subject_rows[subject_code]['name']}"
        if weekly is None:
            missing_weekly.append(label)
        if teacher_row is None:
            missing_teachers.append(label)
        importance_tier = pattern.get("importance_tier")
        if importance_tier and importance_tier not in tier_codes:
            course_option_findings.append(
                (
                    "course.importance_invalid",
                    "课程重要性等级无效",
                    f"{label}使用了未定义的等级{importance_tier}。",
                )
            )
        normalized_pattern = normalize_semantic({"course_patterns": [pattern]})["course_patterns"][
            0
        ]
        time_preferences = dict(
            normalized_pattern.get("time_preferences")
            if "time_preferences" in normalized_pattern
            else matched_requirement.time_preferences
            if matched_requirement
            else {}
        )
        if any(str(key) not in band_keys for key in time_preferences):
            course_option_findings.append(
                (
                    "course.time_band_invalid",
                    "课程时间偏好无效",
                    f"{label}引用的时间段不在本学期作息中。",
                )
            )
        for preference in time_preferences.values():
            policy = preference.get("policy") if isinstance(preference, dict) else preference
            priority = preference.get("priority", 3) if isinstance(preference, dict) else 3
            if (
                policy not in {"preferred", "avoid", "neutral", "forbidden"}
                or isinstance(priority, bool)
                or not isinstance(priority, int)
                or not 1 <= priority <= 5
            ):
                course_option_findings.append(
                    (
                        "course.time_preference_invalid",
                        "课程时间偏好无效",
                        f"{label}请在资料编辑器选择偏好、避开或中性，以及1到5的优先级。",
                    )
                )
        course_rows.append(
            {
                "class_name": class_name,
                "target_type": matched_requirement.target_type
                if matched_requirement
                else "teaching_class"
                if class_name in teaching_targets
                else "admin_class",
                "grade": grade,
                "subject_code": subject_code,
                "subject_name": subject_rows[subject_code]["name"],
                "teacher_employee_no": (teacher_row.get("employee_no") if teacher_row else None),
                "teacher_name": teacher_row.get("name") if teacher_row else None,
                "room_name": pattern.get("room_name")
                or next(iter(pattern.get("candidate_room_names") or []), None),
                "weekly_lessons": weekly,
                "duration": int(pattern.get("duration") or 1),
                "candidate_teacher_names": list(pattern.get("candidate_teacher_names") or []),
                "candidate_room_names": list(pattern.get("candidate_room_names") or []),
                "importance_tier": importance_tier,
                "time_preferences": time_preferences,
                "operation": "reuse" if matched_requirement else "create",
                "existing_id": (matched_requirement.id if matched_requirement else None),
            }
        )

    activities = [
        {
            "name": str(item.get("name") or "固定活动"),
            "grade": item.get("grade"),
            "class_names": _expand_class_names(
                item.get("class_names"), str(item.get("grade") or default_grade)
            ),
            "slots": list(item.get("slots") or []),
            "display_mode": item.get("display_mode") or "unknown",
            "teacher_names": list(item.get("teacher_names") or []),
            "room_names": list(item.get("room_names") or []),
        }
        for item in draft.get("activities", [])
        if isinstance(item, dict)
    ]
    rules = [
        {
            "rule_type": item.get("rule_type"),
            "hardness": item.get("hardness", "hard"),
            "course_refs": [
                {
                    **ref,
                    "class_name": (
                        _expand_class_names(
                            [ref.get("class_name")],
                            str(ref.get("grade") or default_grade),
                        )
                        or [str(ref.get("class_name") or "")]
                    )[0],
                }
                for ref in item.get("course_refs") or []
                if isinstance(ref, dict)
            ],
            "parameters": normalize_semantic({"rule_intents": [item]})["rule_intents"][0].get(
                "parameters", {}
            ),
        }
        for item in draft.get("rule_intents", [])
        if isinstance(item, dict)
    ]
    findings: list[dict[str, Any]] = business_findings

    def constraint_sources(refs: list[tuple[str, str]]) -> list[str]:
        return [
            fact["source_ref"]
            for section in ("constraints", "courses")
            for fact in (draft.get("_business_sources") or {}).get(section, [])
            if (fact["class_name"], fact["subject_name"]) in refs
        ]

    def finding(
        code: str,
        title: str,
        detail: str,
        *,
        source_refs: list[str] | None = None,
        affected_refs: list[tuple[str, str]] | None = None,
    ) -> None:
        findings.append(
            {
                "code": code,
                "level": "blocking",
                "title": title,
                "detail": detail,
                "sources": [{"source_ref": source} for source in source_refs or []]
                or draft.get("evidence")
                or draft.get("_source_locations")
                or [{"source_ref": "用户排课说明"}],
                "related_entities": [
                    {
                        "type": "course_requirement",
                        "id": row["existing_id"],
                        "label": f"{row['class_name']}{row['subject_name']}",
                    }
                    for row in course_rows
                    if row.get("existing_id")
                    and (
                        affected_refs is None
                        or (row["class_name"], row["subject_name"]) in affected_refs
                    )
                ]
                or [
                    {
                        "type": "schedule_scope",
                        "id": job.term_id,
                        "label": str(draft.get("schedule_scope") or "待明确范围"),
                    }
                ],
            }
        )

    for name in sorted(ambiguous_target_names & {row["class_name"] for row in course_rows}):
        finding(
            "target.ambiguous",
            "班级对象类型不明确",
            f"{name}同时是行政班和教学班，请说明对象类型。",
        )

    for code, title, detail in course_option_findings:
        finding(code, title, detail)

    definition = draft.get("schedule_definition")
    if definition:
        try:
            validate_definition(definition)
        except (DomainError, KeyError, TypeError, ValueError) as exc:
            finding("schedule_config.invalid", "作息定义不完整", str(exc))
    if not published and not definition:
        finding(
            "schedule_config.missing",
            "尚未发布作息",
            "请先创建并发布本学期作息，或说明需要建立的每日节次。",
        )
    if ambiguous_teachers:
        finding(
            "teacher.ambiguous",
            "存在同名教师",
            "请提供正式工号以区分这些教师：" + "、".join(ambiguous_teachers),
        )
    missing_capacity = [
        row["name"]
        for row in teacher_rows.values()
        if row.get("weekly_capacity") is None and row.get("operation") != "reuse"
    ]
    invalid_capacity = [
        row["name"]
        for row in teacher_rows.values()
        if row.get("weekly_capacity") is not None
        and (not isinstance(row["weekly_capacity"], int) or row["weekly_capacity"] <= 0)
    ]
    if missing_capacity:
        finding(
            "teacher.capacity_missing",
            "教师周容量缺失",
            "请提供教师每周最多可排课节数：" + "、".join(missing_capacity[:12]),
        )
    if invalid_capacity:
        finding(
            "teacher.capacity_invalid",
            "教师周容量无效",
            "教师周容量必须是正整数：" + "、".join(invalid_capacity[:12]),
        )
    if unresolved_teacher_slots:
        finding(
            "teacher.slot_unresolved",
            "教师时间限制无法对应作息",
            "请修正这些不可排或偏好时间：" + "、".join(unresolved_teacher_slots[:12]),
        )
    if missing_weekly:
        finding(
            "course.weekly_lessons_missing",
            "缺少课程周课时",
            "请提供这些课程的周课时，可按科目统一说明：" + "、".join(missing_weekly[:12]),
        )
    if missing_teachers:
        finding(
            "course.teacher_missing",
            "缺少任课教师",
            "请说明教师姓名、任教学科和班级：" + "、".join(missing_teachers[:12]),
        )
    if course_rows and not rooms and not room_rows:
        finding(
            "room.inventory_missing",
            "缺少教室资料",
            "请至少提供可用教室名称与容量；课程未指定教室时可使用行政班固定教室。",
        )
    unknown_activities = [item["name"] for item in activities if item["display_mode"] == "unknown"]
    if unknown_activities:
        finding(
            "activity.mode_unknown",
            "活动显示方式不明确",
            f"“{unknown_activities[0]}”应显示在课表中，还是只预留不可排时间？",
        )
    if published:
        configured_slots, _ = assigned_periods(db, published)
        valid_slots = {str(item["key"]) for item in configured_slots}
        invalid_activity_slots = [
            f"{activity['name']}：{slot}"
            for activity in activities
            for slot in cast(list[str], activity["slots"])
            if str(slot) not in valid_slots
        ]
        if invalid_activity_slots:
            finding(
                "activity.slot_out_of_range",
                "固定活动时间超出已发布作息",
                "请修正这些活动节次：" + "、".join(invalid_activity_slots[:8]),
            )
    course_keys = {(item["class_name"], item["subject_name"]): item for item in course_rows}
    fixed_resources: dict[tuple[str, str], tuple[str, str]] = {}
    for rule in rules:
        refs = [
            (str(ref.get("class_name") or ""), str(ref.get("subject_name") or ""))
            for ref in rule["course_refs"]
        ]
        missing_refs = [
            f"{left}{right}" for left, right in refs if (left, right) not in course_keys
        ]
        if rule["rule_type"] == "fixed_time" and published:
            key = str(rule["parameters"].get("slot") or "")
            if key not in valid_slots:
                finding(
                    "rule.slot_out_of_range",
                    "规则节次不存在",
                    f"固定课程时间{key}不在已发布作息中，请选择有效节次或补充新作息。",
                    source_refs=constraint_sources(refs),
                    affected_refs=refs,
                )
        if missing_refs:
            finding(
                "rule.reference_missing",
                "规则引用的课程尚未建立",
                "请补充这些课程的任课和课时信息：" + "、".join(missing_refs),
            )
            break
        if rule["rule_type"] == "fixed_time" and rule["hardness"] == "hard":
            slot = str(rule["parameters"].get("slot") or "")
            for ref in refs:
                row = course_keys[ref]
                teacher_no = str(row.get("teacher_employee_no") or "")
                fixed_key = (teacher_no, slot)
                if (
                    teacher_no
                    and fixed_key in fixed_resources
                    and fixed_resources[fixed_key] != ref
                ):
                    finding(
                        "rule.fixed_teacher_conflict",
                        "固定安排存在教师冲突",
                        f"{fixed_resources[fixed_key][0]}{fixed_resources[fixed_key][1]}"
                        f"与{ref[0]}{ref[1]}由同一教师授课，却固定在{slot}。"
                        "请修改或撤销哪条固定安排。",
                        source_refs=constraint_sources([fixed_resources[fixed_key], ref]),
                        affected_refs=[fixed_resources[fixed_key], ref],
                    )
                fixed_resources[fixed_key] = ref
        if rule["rule_type"] == "simultaneous" and len(refs) >= 2:
            selected = [course_keys[item] for item in refs]
            counts = {item.get("weekly_lessons") for item in selected}
            teacher_ids = [
                item.get("teacher_employee_no")
                for item in selected
                if item.get("teacher_employee_no")
            ]
            room_names = [item.get("room_name") for item in selected if item.get("room_name")]
            if None not in counts and len(counts) > 1:
                finding(
                    "rule.simultaneous_lesson_mismatch",
                    "同步课程周次数不同",
                    "同步课程周课时不同，请说明是只同步共同次数，还是调整为相同周课时。",
                )
                break
            if len(teacher_ids) != len(set(teacher_ids)):
                finding(
                    "rule.simultaneous_teacher_conflict",
                    "同步课程存在教师冲突",
                    "要求同时开始的课程不能由同一位教师授课，请调整任课关系。",
                )
                break
            if len(room_names) != len(set(room_names)):
                finding(
                    "rule.simultaneous_room_conflict",
                    "同步课程存在教室冲突",
                    "要求同时开始的课程不能使用同一间教室，请调整教室关系。",
                )
                break

    for item in draft.get("unresolved", []):
        finding(
            "semantic.unresolved", "仍有未明确事实", str(item.get("reason") or item.get("field"))
        )
    for row in room_rows.values():
        if row["operation"] == "create" and (
            not isinstance(row["capacity"], int) or row["capacity"] < 1
        ):
            finding(
                "room.capacity_missing", "缺少教室容量", f"请提供教室{row['name']}的正整数容量。"
            )
    for row in course_rows:
        consecutive = next(
            (
                rule
                for rule in rules
                if rule["rule_type"] == "consecutive"
                and any(
                    ref["class_name"] == row["class_name"]
                    and ref["subject_name"] == row["subject_name"]
                    for ref in rule["course_refs"]
                )
                and "block_length" in rule["parameters"]
            ),
            None,
        )
        # v2 rules define the session pattern; duration is only the fallback
        # for courses without a mixed block/single pattern.
        if consecutive:
            row["duration"] = 1
        if row["class_name"] not in class_rows and row["class_name"] not in existing_classes:
            finding(
                "course.class_missing",
                "课程班级不明确",
                f"请说明{row['class_name']}的年级和班级信息。",
            )
        weekly = row.get("weekly_lessons")
        duration = row.get("duration", 1)
        if weekly is not None and (
            not isinstance(weekly, int) or weekly < 1 or duration < 1 or weekly % duration
        ):
            finding(
                "course.lesson_pattern",
                "课时组合不合法",
                f"{row['class_name']}{row['subject_name']}的周总节数必须是单次时长的正整数倍。",
            )
        if row.get("room_name") and row["room_name"] not in {*existing_rooms, *room_rows}:
            finding(
                "course.room_unknown",
                "课程引用未知教室",
                f"请补充教室{row['room_name']}的容量和用途。",
            )
        room_name = row.get("room_name")
        target = existing_classes.get(row["class_name"])
        if room_name and target:
            room = existing_rooms.get(room_name)
            capacity = (room_rows.get(room_name) or {}).get(
                "capacity", room.capacity if room else None
            )
            size = getattr(target, "student_count", None)
            if row["target_type"] == "teaching_class":
                from sqlalchemy import func

                from backend.infrastructure.models import TeachingClassMembership

                size = db.scalar(
                    select(func.count())
                    .select_from(TeachingClassMembership)
                    .where(TeachingClassMembership.teaching_class_id == target.id)
                )
            if isinstance(capacity, int) and isinstance(size, int) and capacity < size:
                finding(
                    "room.capacity_insufficient",
                    "教室容量不足",
                    f"{row['class_name']}有{size}人，但{room_name}容量为{capacity}。请更换教室或核实容量资料。",
                    source_refs=[
                        fact["source_ref"]
                        for section in ("rooms", "class_counts")
                        for fact in (draft.get("_business_sources") or {}).get(section, [])
                        if fact.get("name") == room_name
                        or fact.get("class_name") == row["class_name"]
                    ],
                    affected_refs=[(row["class_name"], row["subject_name"])],
                )
        if not row.get("room_name") and row["operation"] == "create":
            target = existing_classes.get(row["class_name"])
            room = next(
                (r for r in rooms if target and r.id == getattr(target, "fixed_room_id", None)),
                None,
            )
            if room:
                row["room_name"] = room.name
            else:
                finding(
                    "course.room_missing",
                    "课程尚未分配教室",
                    f"请指定{row['class_name']}{row['subject_name']}的教室，或设置该班固定教室。",
                )
    for rule in rules:
        params = dict(rule["parameters"])
        refs = rule["course_refs"]
        if rule["rule_type"] in {"simultaneous", "not_simultaneous"}:
            params["requirement_ids"] = [f"draft-{i}" for i, _ in enumerate(refs)]
        if rule["rule_type"] == "precedence":
            if len(refs) != 2 or "occurrence" not in params:
                finding(
                    "rule.precedence_scope",
                    "先后规则次数不明确",
                    "请说明前置和后置课程，以及该规则适用于每周第几次课。",
                )
            params.update(before_requirement_id="draft-before", after_requirement_id="draft-after")
        if not refs:
            finding(
                "rule.scope_empty",
                "规则没有作用对象",
                f"请说明{rule['rule_type']}适用的班级和课程。",
            )
        definition_rule = RuleDefinition(
            id="draft",
            rule_type=str(rule["rule_type"]),
            schema_version=2
            if rule["rule_type"] == "consecutive" and "block_length" in params
            else 1,
            scope={"type": "requirement_multi"},
            hardness=str(rule["hardness"]),
            weight_level=3,
            parameters=params,
        )
        registry = RuleRegistry.default()
        handler = registry.handler_for(definition_rule)
        for error in registry.validate(definition_rule):
            for form_field in handler.form_fields:
                error = error.replace(form_field["key"], form_field["label"])
            finding(
                "rule.invalid",
                "规则参数不完整",
                f"{handler.label}：{error}。可在编辑资料中的排课规则修正。",
            )
        if rule["rule_type"] == "consecutive" and not registry.validate(definition_rule):
            total = params.get("block_length", params.get("duration", 1)) * params.get(
                "block_occurrences_per_week", 1
            ) + params.get("single_occurrences_per_week", 0)
            for ref in refs:
                course = next(
                    (
                        c
                        for c in course_rows
                        if c["class_name"] == ref["class_name"]
                        and c["subject_name"] == ref["subject_name"]
                    ),
                    None,
                )
                if course and course["weekly_lessons"] != total:
                    finding(
                        "rule.consecutive_total",
                        "连堂次数与周课时不符",
                        f"{ref['class_name']}{ref['subject_name']}规则合计{total}节，课程每周{course['weekly_lessons']}节，请编辑课程或连堂次数。",
                    )
                if course:
                    teacher = next(
                        (t for t in teacher_rows.values() if t["name"] == course["teacher_name"]),
                        None,
                    )
                    existing_teacher = next(
                        (
                            t
                            for t in existing_teachers
                            if t.name == course["teacher_name"]
                            and t.subject_code == course["subject_code"]
                        ),
                        None,
                    )
                    permission = teacher.get("allow_double_period") if teacher else None
                    if permission is None and existing_teacher:
                        permission = existing_teacher.allow_double_period
                    if permission is False:
                        finding(
                            "rule.teacher_double_period_forbidden",
                            "连堂与教师限制冲突",
                            f"{course['teacher_name']}的现有教师设置禁止连堂，请核实教师是否允许连堂，并在编辑资料的教师设置中修正。",
                        )
    if int(draft.get("schema_version", 2)) >= 3:
        categories = {
            "teacher_limits": "教师负载上限和不可用时间",
            "room_policy": "教室分配与容量",
            "preferences": "课程软偏好",
            "walking": "是否需要选科走班",
            "scope": "本次排课范围与生效时间",
        }
        for key, label in categories.items():
            if key not in draft.get("reviewed_categories", []):
                finding(
                    "review." + key,
                    "请确认排课政策",
                    f"请确认{label}；无额外限制可明确回答无特殊要求。",
                )
    if int(draft.get("schema_version", 2)) >= 4:
        schedule_scope = draft.get("schedule_scope") or {}
        term = db.get(Term, job.term_id)
        if not schedule_scope:
            finding(
                "scope.missing",
                "排课范围未明确",
                "请说明排课范围和生效日期；可以回答“本学期全部”。",
            )
        else:
            if schedule_scope.get("type") not in {"all", "grade", "class"} or (
                schedule_scope.get("type") == "all"
                and (schedule_scope.get("grades") or schedule_scope.get("class_names"))
            ):
                finding(
                    "scope.invalid",
                    "排课范围冲突",
                    "请明确是全校、指定年级还是指定班级排课；整个学期仅表示日期范围。",
                )
            if schedule_scope.get("type") == "grade" and not schedule_scope.get("grades"):
                finding("scope.grades_missing", "排课年级未明确", "请列出需要排课的年级。")
            if schedule_scope.get("type") == "class" and not schedule_scope.get("class_names"):
                finding("scope.classes_missing", "排课班级未明确", "请列出需要排课的班级。")
            unknown_classes = set(schedule_scope.get("class_names") or []) - (
                set(existing_classes) | set(class_rows)
            )
            if unknown_classes:
                finding(
                    "scope.classes_unknown",
                    "排课班级不存在",
                    "请核对排课班级：" + "、".join(sorted(unknown_classes)),
                )
            if not schedule_scope.get("all_term"):
                try:
                    start = date.fromisoformat(str(schedule_scope.get("effective_from") or ""))
                    end = date.fromisoformat(str(schedule_scope.get("effective_to") or ""))
                    if start > end or (term and (start < term.starts_on or end > term.ends_on)):
                        raise ValueError
                except ValueError:
                    finding(
                        "scope.dates_invalid",
                        "生效日期未明确",
                        "请给出本学期内有效的起止日期，或回答“本学期全部”。",
                    )
        if not draft.get("additional_restrictions_confirmed"):
            finding(
                "restrictions.unconfirmed",
                "额外限制未确认",
                "请说明是否有其他排课限制；如果没有，请明确回答“无额外限制”。",
            )

    grouping_draft = None
    policy = draft.get("grouping_policy")
    if policy:
        from backend.services.grouping import propose_grouping

        staged = None
        try:
            staged = db.begin_nested()
            if draft.get("_students"):
                from backend.services.tabular_intake import commit_students

                for class_row in class_rows.values():
                    if class_row["operation"] == "create":
                        db.add(
                            AdminClass(
                                school_id=job.school_id,
                                term_id=job.term_id,
                                name=class_row["name"],
                                grade=class_row["grade"],
                                class_type=class_row["class_type"],
                                student_count=0,
                            )
                        )
                db.flush()
                commit_students(db, job.school_id, job.term_id, draft["_students"])
            for row in subject_rows.values():
                if row["operation"] == "create":
                    db.add(Subject(school_id=job.school_id, code=row["code"], name=row["name"]))
            for row in teacher_rows.values():
                if row["operation"] == "create":
                    db.add(
                        Teacher(
                            school_id=job.school_id,
                            employee_no=row["employee_no"],
                            name=row["name"],
                            subject_code=row["subject_code"],
                            weekly_capacity=int(row.get("weekly_capacity") or 0),
                            unavailable_slots=row["unavailable_slots"],
                        )
                    )
            for row in room_rows.values():
                if row["operation"] == "create" and row.get("capacity"):
                    db.add(
                        Room(
                            school_id=job.school_id,
                            name=row["name"],
                            capacity=row["capacity"],
                            room_type=row["room_type"],
                            allows_walking=row["allows_walking"],
                            unavailable_slots=row["unavailable_slots"],
                        )
                    )
            db.flush()
            grouping_draft = propose_grouping(
                db,
                job.school_id,
                job.term_id,
                list(policy.get("grades") or []),
                int(policy.get("max_size") or 0),
                dict(policy.get("weekly_lessons") or {}),
                time_limit_seconds=30,
            )
            if draft.get("_students"):
                # Replace temporary database IDs with stable roster references for confirmation.
                from backend.infrastructure.models import Student

                student_numbers = {
                    s.id: s.student_no
                    for s in db.scalars(select(Student).where(Student.school_id == job.school_id))
                }
                for group in grouping_draft["groups"]:
                    group["student_numbers"] = [
                        student_numbers[sid] for sid in group["student_ids"]
                    ]
            teacher_numbers = {
                t.id: t.employee_no
                for t in db.scalars(select(Teacher).where(Teacher.school_id == job.school_id))
            }
            staged_room_names = {
                r.id: r.name
                for r in db.scalars(select(Room).where(Room.school_id == job.school_id))
            }
            for group in grouping_draft["groups"]:
                group["teacher_numbers"] = [
                    teacher_numbers[t] for t in group.get("candidate_teacher_ids", [])
                ]
                group["room_names"] = [
                    staged_room_names[r] for r in group.get("candidate_room_ids", [])
                ]
            staged.rollback()
            for problem in grouping_draft["findings"]:
                finding("grouping.incomplete", "走班编班资料不完整", str(problem))
        except (DomainError, ValueError, TypeError) as exc:
            finding("grouping.invalid", "编班政策不完整", str(exc))
        finally:
            if staged is not None and staged.is_active:
                staged.rollback()
    if not course_rows and not policy:
        finding("course.empty", "尚未建立课程需求", "请提供需要安排的班级、科目和周总课时。")
    normalized_scope = dict(draft.get("schedule_scope") or {})
    if normalized_scope.get("all_term"):
        term = db.get(Term, job.term_id)
        if term:
            normalized_scope["effective_from"] = term.starts_on.isoformat()
            normalized_scope["effective_to"] = term.ends_on.isoformat()
    plan = {
        "grouping_draft": grouping_draft,
        "students": [
            *draft.get("_students", []),
            *[
                {
                    **row,
                    "selection": [
                        subject_identity(str(item))[0] for item in row.get("selection", [])
                    ],
                }
                for row in draft.get("students", [])
            ],
        ],
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "schedule_definition": definition,
        "grouping_policy": draft.get("grouping_policy"),
        "defaults": {
            "duration": "未指定时按单节；请在汇总中确认",
            "class_type": "普通班",
            "teacher_capacity": "教师周容量必须明确且为正数",
        },
        "classes": list(class_rows.values()),
        "subjects": list(subject_rows.values()),
        "teachers": list(teacher_rows.values()),
        "rooms": list(room_rows.values()),
        "courses": course_rows,
        "activities": activities,
        "rules": rules,
        "schedule_scope": normalized_scope or None,
        "course_priority_scheme": draft.get("course_priority_scheme"),
        "summary": {
            "creates": sum(
                item["operation"] == "create"
                for group in (
                    class_rows.values(),
                    subject_rows.values(),
                    teacher_rows.values(),
                    room_rows.values(),
                    course_rows,
                )
                for item in group
            )
            + len(activities)
            + len(rules),
            "reuses": sum(
                item["operation"] == "reuse"
                for group in (
                    class_rows.values(),
                    subject_rows.values(),
                    teacher_rows.values(),
                    room_rows.values(),
                    course_rows,
                )
                for item in group
            ),
            "blocking": len(findings),
        },
    }
    question = (
        {
            "code": findings[0]["code"],
            "question": findings[0]["detail"],
            "required": True,
        }
        if findings
        else None
    )
    return plan, findings, question


def preflight_intake_plan(
    db: Session, job: AIConversionJob, plan: dict[str, Any]
) -> list[dict[str, Any]]:
    """Exercise the actual commit path inside a savepoint and roll it back."""
    db.flush()
    savepoint = db.begin_nested()
    try:
        job.status = "ready_for_confirmation"
        job.compiled_plan = copy.deepcopy(plan)
        confirm_intake_session(db, job, actor_id=job.created_by)
        db.flush()
        return []
    except DomainError as exc:
        return [
            {
                "code": exc.code,
                "level": "blocking",
                "title": exc.title,
                "detail": exc.detail or exc.title,
            }
        ]
    except (IntegrityError, ValueError, TypeError) as exc:
        return [
            {
                "code": "ai.preflight_invalid",
                "level": "blocking",
                "title": "提交前检查未通过",
                "detail": f"请核对资料中的引用、数值和重复项：{type(exc).__name__}",
            }
        ]
    finally:
        if savepoint.is_active:
            savepoint.rollback()
        db.expire(job)
