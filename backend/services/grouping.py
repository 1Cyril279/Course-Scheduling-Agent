"""Reviewable CP-SAT grouping; never manufactures students, staff or rooms."""

from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from typing import Any

from ortools.sat.python import cp_model
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Room,
    Student,
    Subject,
    Teacher,
    TeachingClass,
    TeachingClassMembership,
)
from backend.modules.ai_intake.semantic import subject_identity
from backend.services.dialogue import digest
from backend.shared.errors import DomainError


def group_students(
    students: list[dict[str, Any]],
    max_size: int,
    *,
    time_limit_seconds: float = 60,
    seed: int = 1,
    locked: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not 1 <= max_size <= 200:
        raise DomainError("grouping.capacity", "教学班容量必须在1到200之间")
    started = time.monotonic()
    deadline = started + time_limit_seconds
    groups = list(locked or [])
    assigned = {(sid, g["subject_code"]) for g in groups for sid in g["student_ids"]}
    cohorts: dict[tuple[str, str], dict[tuple[str, ...], list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for student in students:
        selection = tuple(sorted({subject_identity(s)[0] for s in student["selection"]}))
        for subject in selection:
            if (student["id"], subject) not in assigned:
                cohorts[(student["grade"], subject)][selection].append(student["id"])
    for (grade, subject), buckets in sorted(cohorts.items()):
        total = sum(len(ids) for ids in buckets.values())
        count = math.ceil(total / max_size)
        model = cp_model.CpModel()
        quantities: dict[tuple[int, int], Any] = {}
        ordered = sorted(buckets.items())
        for i, (_, ids) in enumerate(ordered):
            for k in range(count):
                quantities[i, k] = model.NewIntVar(0, min(len(ids), max_size), f"q{i}_{k}")
            model.Add(sum(quantities[i, k] for k in range(count)) == len(ids))
        sizes = []
        for k in range(count):
            size = model.NewIntVar(1, max_size, f"size{k}")
            model.Add(size == sum(quantities[i, k] for i in range(len(ordered))))
            sizes.append(size)
        low, high = model.NewIntVar(1, max_size, "low"), model.NewIntVar(1, max_size, "high")
        model.AddMinEquality(low, sizes)
        model.AddMaxEquality(high, sizes)
        model.Minimize(high - low)
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0, deadline - time.monotonic())
        solver.parameters.random_seed = seed
        solver.parameters.num_search_workers = 1
        status = solver.Solve(model)
        if status not in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
            return {
                "status": "unknown" if status == cp_model.UNKNOWN else "infeasible",
                "groups": [],
                "findings": ["编班未获得完整方案"],
            }
        members: list[list[str]] = [[] for _ in range(count)]
        for i, (_, ids) in enumerate(ordered):
            offset = 0
            for k in range(count):
                size = solver.Value(quantities[i, k])
                members[k].extend(sorted(ids)[offset : offset + size])
                offset += size
        for k, ids in enumerate(members):
            groups.append(
                {
                    "name": f"{grade}-{subject}-自动{k + 1}",
                    "grade": grade,
                    "subject_code": subject,
                    "max_size": max_size,
                    "student_ids": ids,
                }
            )
    errors = validate_grouping(students, groups)
    return {
        "status": "invalid" if errors else "ready",
        "groups": groups,
        "findings": errors,
        "metrics": {
            "wall_time": time.monotonic() - started,
            "seed": seed,
            "students": len(students),
            "classes": len(groups),
        },
    }


def validate_grouping(students: list[dict[str, Any]], groups: list[dict[str, Any]]) -> list[str]:
    people = {s["id"]: s for s in students}
    expected = Counter(
        (s["id"], subject_identity(subject)[0]) for s in students for subject in set(s["selection"])
    )
    actual: Counter[tuple[str, str]] = Counter()
    errors = []
    for group in groups:
        ids = group["student_ids"]
        if not ids or len(ids) > group["max_size"] or len(ids) != len(set(ids)):
            errors.append(f"{group['name']}班额或成员重复不合法")
        for sid in ids:
            if sid not in people or people[sid]["grade"] != group["grade"]:
                errors.append(f"{group['name']}存在未知学生或跨年级成员")
            actual[sid, group["subject_code"]] += 1
    if expected != actual:
        errors.append("选科覆盖不完整：每名学生每个选科必须恰好进入一个教学班")
    return errors


def propose_grouping(
    db: Session,
    school_id: str,
    term_id: str,
    grades: list[str],
    max_size: int,
    weekly_lessons: dict[str, int],
    time_limit_seconds: float = 1800,
) -> dict[str, Any]:
    classes = {
        c.id: c
        for c in db.scalars(
            select(AdminClass).where(
                AdminClass.school_id == school_id,
                AdminClass.term_id == term_id,
                AdminClass.grade.in_(grades),
            )
        )
    }
    students = [
        {"id": s.id, "grade": classes[s.admin_class_id].grade, "selection": s.selection}
        for s in db.scalars(
            select(Student).where(
                Student.school_id == school_id, Student.admin_class_id.in_(classes)
            )
        )
    ]
    if not students:
        return {"status": "invalid", "groups": [], "findings": ["请先导入本次年级的学生选科名单"]}
    subjects = {
        s.code: s for s in db.scalars(select(Subject).where(Subject.school_id == school_id))
    }
    teachers = list(
        db.scalars(select(Teacher).where(Teacher.school_id == school_id, Teacher.active.is_(True)))
    )
    rooms = list(
        db.scalars(select(Room).where(Room.school_id == school_id, Room.allows_walking.is_(True)))
    )
    existing = list(
        db.scalars(
            select(TeachingClass).where(
                TeachingClass.school_id == school_id,
                TeachingClass.term_id == term_id,
                TeachingClass.grade.in_(grades),
            )
        )
    )
    by_subject_id = {s.id: s for s in subjects.values()}
    locked = []
    for group in existing:
        ids = list(
            db.scalars(
                select(TeachingClassMembership.student_id).where(
                    TeachingClassMembership.school_id == school_id,
                    TeachingClassMembership.teaching_class_id == group.id,
                )
            )
        )
        if ids:
            locked.append(
                {
                    "name": group.name,
                    "grade": group.grade,
                    "existing_id": group.id,
                    "subject_code": by_subject_id[group.subject_id].code,
                    "max_size": group.max_size,
                    "student_ids": ids,
                }
            )
    draft = group_students(students, max_size, time_limit_seconds=time_limit_seconds, locked=locked)
    lessons = {subject_identity(k)[0]: v for k, v in weekly_lessons.items()}
    for group in draft["groups"]:
        if group.get("existing_id"):
            continue
        subject = subjects.get(group["subject_code"])
        candidates = [
            t.id
            for t in teachers
            if t.subject_code == group["subject_code"]
            and (not t.grade_ids or group["grade"] in t.grade_ids)
        ]
        locations = [
            r.id
            for r in rooms
            if r.capacity >= len(group["student_ids"])
            and (not subject or not subject.room_type or subject.room_type == r.room_type)
        ]
        weekly = lessons.get(group["subject_code"])
        if subject is None or not candidates or not locations or not weekly or weekly < 1:
            draft["findings"].append(f"{group['name']}缺少科目、合格教师、教室或周课时")
        group.update(
            subject_id=subject.id if subject else None,
            candidate_teacher_ids=candidates,
            candidate_room_ids=locations,
            weekly_lessons=weekly,
        )
    draft["status"] = "invalid" if draft["findings"] else "ready"
    draft["input_digest"] = digest(students)
    return draft


def commit_grouping(db: Session, school_id: str, term_id: str, draft: dict[str, Any]) -> list[str]:
    if draft.get("status") != "ready":
        raise DomainError("grouping.not_ready", "编班草案仍有未解决问题", status=409)
    result = []
    for row in draft["groups"]:
        if row.get("existing_id"):
            continue
        group = TeachingClass(
            school_id=school_id,
            term_id=term_id,
            name=row["name"],
            grade=row["grade"],
            subject_id=row["subject_id"],
            teacher_id=row["candidate_teacher_ids"][0],
            room_id=row["candidate_room_ids"][0],
            max_size=row["max_size"],
            weekly_lessons=row["weekly_lessons"],
        )
        db.add(group)
        db.flush()
        for sid in row["student_ids"]:
            db.add(
                TeachingClassMembership(
                    school_id=school_id, teaching_class_id=group.id, student_id=sid
                )
            )
        db.add(
            CourseRequirement(
                school_id=school_id,
                term_id=term_id,
                subject_id=group.subject_id,
                target_type="teaching_class",
                target_id=group.id,
                teacher_id=group.teacher_id,
                room_id=group.room_id,
                weekly_lessons=group.weekly_lessons,
                duration=1,
                resource_options={
                    "automatic_grouping": True,
                    "teacher_ids": row["candidate_teacher_ids"],
                    "room_ids": row["candidate_room_ids"],
                },
            )
        )
        result.append(group.id)
    db.flush()
    return result
