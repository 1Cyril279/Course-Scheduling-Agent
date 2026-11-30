from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.routes import _version_display_metadata
from backend.infrastructure.models import (
    AdminClass,
    Base,
    School,
    Student,
    Subject,
    TeachingClass,
    TeachingClassMembership,
    Term,
)


def test_walking_projection_uses_members_and_only_visible_targets(monkeypatch) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        school = School(name="走班显示测试")
        db.add(school)
        db.flush()
        term = Term(
            school_id=school.id,
            academic_year="2026",
            semester="1",
            starts_on=date(2026, 9, 1),
            ends_on=date(2027, 1, 31),
        )
        subject = Subject(school_id=school.id, code="PHY", name="物理")
        db.add_all([term, subject])
        db.flush()
        classes = [
            AdminClass(school_id=school.id, term_id=term.id, name=f"高二{i}班", grade="高二")
            for i in range(1, 4)
        ]
        # The teaching class name deliberately mentions another class. Actual
        # membership, rather than this misleading name, determines projection.
        group = TeachingClass(
            school_id=school.id,
            term_id=term.id,
            name="高二3班物理组",
            grade="高二",
            subject_id=subject.id,
        )
        db.add_all([*classes, group])
        db.flush()
        students = [
            Student(
                school_id=school.id, student_no=f"S{i}", name=f"学生{i}", admin_class_id=klass.id
            )
            for i, klass in enumerate(classes)
        ]
        db.add_all(students)
        db.flush()
        db.add_all(
            [
                TeachingClassMembership(
                    school_id=school.id, teaching_class_id=group.id, student_id=student.id
                )
                for student in students[:2]
            ]
        )
        db.flush()

        def entry(kind, identifier):
            return SimpleNamespace(
                target_type=kind, target_id=identifier, teacher_id="unused", room_id=None
            )

        visible = [entry("admin_class", klass.id) for klass in classes]
        visible.append(entry("teaching_class", group.id))
        monkeypatch.setattr(
            "backend.api.version_routes._visible_version_entries", lambda *args: visible
        )
        context = SimpleNamespace(school_id=school.id)
        result = _version_display_metadata(db, context, "version")
        assert result["admin_class_teaching_classes"] == {
            classes[0].id: [group.id],
            classes[1].id: [group.id],
        }
        assert "学生" not in str(result)

        visible[:] = [entry("admin_class", classes[0].id), entry("teaching_class", group.id)]
        restricted = _version_display_metadata(db, context, "version")
        assert restricted["admin_class_teaching_classes"] == {classes[0].id: [group.id]}

        visible[:] = [entry("admin_class", classes[0].id)]
        without_group = _version_display_metadata(db, context, "version")
        assert without_group["admin_class_teaching_classes"] == {}
    engine.dispose()
