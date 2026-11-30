from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.api.security import AuthContext, get_auth_context
from backend.api.version_routes import router
from backend.infrastructure.database import Base, get_db
from backend.infrastructure.models import (
    AdminClass,
    ScheduleEntry,
    ScheduleSnapshot,
    ScheduleVersion,
    School,
    User,
    UserSession,
)
from backend.services.schedule_diff import compare_assignments


def entry(version: str, occurrence: int, period: str, **fields: Any) -> ScheduleEntry:
    return ScheduleEntry(
        **{
            "school_id": "school",
            "version_id": version,
            "requirement_id": "physics",
            "occurrence": occurrence,
            "day": 1,
            "period_id": period,
            "teacher_id": "teacher",
            "room_id": "room",
            "target_type": "admin_class",
            "target_id": "class",
            "duration": 1,
            "walking_group_id": None,
            **fields,
        }
    )


def test_real_difference_cancels_identical_assignments_before_counting_changes() -> None:
    before = [entry("before", i, period) for i, period in enumerate(("a", "b", "c"))]
    after = [entry("after", i, period) for i, period in enumerate(("d", "a", "b"))]
    diff = compare_assignments(before, after)
    assert diff["count"] == 3
    assert diff["actual_count"] == diff["actual_moved"] == 1
    (change,) = diff["actual_changes"]
    assert [item["period_id"] for item in change["before"]] == ["c"]
    assert [item["period_id"] for item in change["after"]] == ["d"]

    after[0].period_id = "c"
    diff = compare_assignments(before, after)
    assert diff["count"] == 3
    assert diff["actual_count"] == 0


def test_real_difference_preserves_resources_duration_and_additions() -> None:
    before = [
        entry("before", 0, "a"),
        entry("before", 1, "b", room_id=None),
        entry("before", 0, "c", requirement_id="removed"),
    ]
    after = [
        entry("after", 0, "a", duration=2),
        entry("after", 1, "b", room_id="other", teacher_id="substitute"),
        entry("after", 0, "c", requirement_id="added"),
    ]
    diff = compare_assignments(before, after)
    assert [
        diff[key] for key in ("actual_count", "actual_moved", "actual_added", "actual_removed")
    ] == [
        4,
        2,
        1,
        1,
    ]


@pytest.mark.parametrize(
    ("roster", "after_roster", "period", "role", "expected"),
    [
        ({}, {"student_ids": ["A"]}, "d", "system_admin", (None, "roster_incomplete")),
        (
            {"student_ids": []},
            {"student_ids": []},
            "d",
            "system_admin",
            (
                None,
                "roster_incomplete",
            ),
        ),
        (
            {"student_ids": ["A"], "declared_student_count": 52},
            {"student_ids": ["A"]},
            "d",
            "system_admin",
            (None, "roster_incomplete"),
        ),
        (
            {"student_ids": ["A", "B"]},
            {"student_ids": ["B", "C"]},
            "d",
            "system_admin",
            (3, "counted"),
        ),
        ({"student_ids": []}, {"student_ids": []}, "c", "system_admin", (0, "counted")),
        ({"student_ids": ["A"]}, {"student_ids": ["B"]}, "d", "teacher", (None, "not_visible")),
        ({"student_ids": []}, {"student_ids": []}, "d", "grade_scheduler", (None, "not_visible")),
    ],
)
def test_version_diff_reports_roster_status_only_with_full_scope(
    roster: dict[str, Any],
    after_roster: dict[str, Any],
    period: str,
    role: str,
    expected: tuple[int | None, str],
) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for version, members, positions in (
            ("before", roster, ("a", "b", "c")),
            ("after", after_roster, (period, "a", "b")),
        ):
            db.add(
                ScheduleSnapshot(
                    id=f"snapshot-{version}",
                    school_id="school",
                    term_id="term",
                    plan_id="plan",
                    data_version=1,
                    rule_version=1,
                    input_hash=version,
                    payload={"requirements": [{"id": "physics", **members}]},
                )
            )
            db.add(
                ScheduleVersion(
                    id=version,
                    school_id="school",
                    term_id="term",
                    snapshot_id=f"snapshot-{version}",
                    name=version,
                    created_by="user",
                    state="published",
                )
            )
            db.add_all(entry(version, i, slot) for i, slot in enumerate(positions))
            if role == "grade_scheduler":
                db.add(entry(version, 0, "e", requirement_id="out-of-scope", target_id="other"))
        db.add_all(
            [
                AdminClass(
                    id="class", name="高一1班", school_id="school", term_id="term", grade="高一"
                ),
                AdminClass(
                    id="other", name="高二1班", school_id="school", term_id="term", grade="高二"
                ),
            ]
        )
        db.commit()

    app = FastAPI()
    app.include_router(router)

    def db_for_request():
        with Session(engine) as db:
            yield db

    context = AuthContext(
        User(id="user", school_id="school", role=role, grade_scope=["高一"], teacher_id="teacher"),
        School(id="school", name="隔离测试学校"),
        UserSession(expires_at=datetime.now(UTC) + timedelta(hours=1)),
    )
    app.dependency_overrides[get_db] = db_for_request
    app.dependency_overrides[get_auth_context] = lambda: context
    with TestClient(app) as client:
        response = client.get("/api/v1/schedule-versions/before/diff?other_version_id=after")
    engine.dispose()
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["actual_count"] == (period == "d")
    assert value["count"] == 3
    assert (value["affected_students"], value["affected_students_status"]) == expected
    assert "student_ids" not in response.text
