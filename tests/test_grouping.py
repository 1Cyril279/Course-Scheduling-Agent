from __future__ import annotations

from backend.services.grouping import group_students, validate_grouping


def test_grouping_exact_selection_coverage_and_locked_members() -> None:
    students = [{"id": str(i), "grade": "高一", "selection": ["物理", "化学"]} for i in range(13)]
    locked = [
        {
            "name": "原教学班",
            "existing_id": "old",
            "grade": "高一",
            "subject_code": "PHY",
            "student_ids": ["0", "1"],
            "max_size": 5,
        }
    ]
    draft = group_students(students, 5, locked=locked)
    assert draft["status"] == "ready"
    assert not validate_grouping(students, draft["groups"])
    assert draft["groups"][0]["student_ids"] == ["0", "1"]
    assert all(len(g["student_ids"]) <= 5 for g in draft["groups"])


def test_grouping_rejects_cross_grade_and_duplicates() -> None:
    students = [{"id": "a", "grade": "高一", "selection": ["物理"]}]
    bad = [
        {
            "name": "bad",
            "grade": "高二",
            "subject_code": "PHY",
            "max_size": 2,
            "student_ids": ["a", "a"],
        }
    ]
    assert len(validate_grouping(students, bad)) >= 2
