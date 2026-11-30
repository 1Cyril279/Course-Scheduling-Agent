from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.security import hash_password
from backend.infrastructure.database import set_tenant
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Room,
    School,
    Subject,
    Teacher,
    Term,
    User,
)
from backend.services.access_policy import ensure_builtin_roles
from backend.services.schedule_config import create_initial_config, ensure_priority_scheme
from backend.shared.config import get_settings


def seed_development_data(db: Session) -> None:
    settings = get_settings()
    if settings.is_production or not settings.seed_demo or db.scalar(select(School.id).limit(1)):
        return
    school = School(name="江城实验高中", timezone=settings.default_school_timezone)
    db.add(school)
    db.flush()
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        set_tenant(db, school.id)
    roles = ensure_builtin_roles(db, school.id)
    admin = User(
        school_id=school.id,
        username="admin",
        display_name="教务管理员",
        password_hash=hash_password(settings.bootstrap_admin_password),
        role="system_admin",
        role_id=roles["system_admin"].id,
        grade_scope=[],
    )
    db.add(admin)
    db.flush()
    term = Term(
        school_id=school.id,
        academic_year="2026—2027",
        semester="第一学期",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 1, 31),
        active=True,
    )
    db.add(term)
    db.flush()
    ensure_priority_scheme(db, school.id)
    create_initial_config(db, school.id, term.id, admin.id)
    rooms = [
        Room(school_id=school.id, name="高一1班", capacity=56),
        Room(school_id=school.id, name="高一2班", capacity=56),
        Room(
            school_id=school.id,
            name="物理实验室1",
            room_type="物理实验室",
            capacity=56,
        ),
        Room(
            school_id=school.id,
            name="化学实验室1",
            room_type="化学实验室",
            capacity=56,
        ),
    ]
    db.add_all(rooms)
    subjects = [
        Subject(school_id=school.id, code="CHN", name="语文", importance_tier="C"),
        Subject(school_id=school.id, code="MATH", name="数学", importance_tier="A"),
        Subject(school_id=school.id, code="ENG", name="英语", importance_tier="B"),
        Subject(
            school_id=school.id,
            code="PHY",
            name="物理",
            room_type="物理实验室",
            importance_tier="A",
        ),
        Subject(
            school_id=school.id,
            code="CHEM",
            name="化学",
            room_type="化学实验室",
            importance_tier="B",
        ),
    ]
    db.add_all(subjects)
    teachers = [
        Teacher(
            school_id=school.id,
            employee_no="T001",
            name="陈老师",
            subject_code="CHN",
            weekly_capacity=16,
            grade_ids=["高一"],
        ),
        Teacher(
            school_id=school.id,
            employee_no="T002",
            name="张伟",
            subject_code="MATH",
            weekly_capacity=16,
            grade_ids=["高一"],
            unavailable_slots=["1:5", "1:6"],
        ),
        Teacher(
            school_id=school.id,
            employee_no="T003",
            name="李老师",
            subject_code="ENG",
            weekly_capacity=16,
            grade_ids=["高一"],
        ),
        Teacher(
            school_id=school.id,
            employee_no="T004",
            name="王老师",
            subject_code="PHY",
            weekly_capacity=14,
            grade_ids=["高一"],
        ),
    ]
    db.add_all(teachers)
    db.flush()
    admin_class = AdminClass(
        school_id=school.id,
        term_id=term.id,
        name="高一1班",
        grade="高一",
        class_type="普通班",
        head_teacher_id=teachers[0].id,
        fixed_room_id=rooms[0].id,
        student_count=52,
    )
    db.add(admin_class)
    db.flush()
    by_code = {subject.code: subject for subject in subjects}
    for code, teacher, lessons in (
        ("CHN", teachers[0], 5),
        ("MATH", teachers[1], 5),
        ("ENG", teachers[2], 5),
        ("PHY", teachers[3], 3),
    ):
        subject = by_code[code]
        db.add(
            CourseRequirement(
                school_id=school.id,
                term_id=term.id,
                subject_id=subject.id,
                target_type="admin_class",
                target_id=admin_class.id,
                teacher_id=teacher.id,
                room_id=rooms[2].id if code == "PHY" else rooms[0].id,
                weekly_lessons=lessons,
            )
        )
    db.commit()
