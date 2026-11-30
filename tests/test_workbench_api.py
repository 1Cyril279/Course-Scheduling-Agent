"""Coverage for the workbench and base-data changes made in phases 3 and 4."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api.routes import _entries_in_local_scope, _expand_local_scope
from backend.api.security import hash_password
from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    Room,
    ScheduleEntry,
    ScheduleSnapshot,
    ScheduleVersion,
    Subject,
    Teacher,
    User,
)


@pytest.fixture(scope="module")
def admin_client(client: TestClient) -> Iterator[tuple[TestClient, str]]:
    """An administrator session owned by this module.

    The suite shares one cookie jar, and a module that signs in as another role
    leaves an earlier CSRF token bound to a session the client no longer
    presents. Signing in here restores an administrator session for writes.
    """
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert response.status_code == 200, response.text
    yield client, response.json()["csrf_token"]
    # Leave an administrator session behind for any module that runs later.
    client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})


def headers(csrf: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf}


def test_teacher_qualification_blocks_command_and_legacy_publication(admin_client):
    from datetime import date

    from backend.services.timetable import publish_version, validate_version
    from backend.shared.errors import DomainError

    client, csrf = admin_client
    version = _create_completed_version(client, csrf)
    entry = version["entries"][0]
    with SessionLocal() as db:
        requirement = db.get(CourseRequirement, entry["requirement_id"])
        subject = db.get(Subject, requirement.subject_id)
        wrong = db.scalar(select(Teacher).where(Teacher.subject_code != subject.code))
        wrong_id = wrong.id
        proper = Teacher(
            school_id=wrong.school_id,
            employee_no=f"QUAL-{uuid4().hex[:8]}",
            name="同学科代课教师",
            subject_code=subject.code,
            weekly_capacity=30,
        )
        db.add(proper)
        db.commit()
        proper_id = proper.id
    response = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        headers={**headers(csrf), "Idempotency-Key": str(uuid4())},
        json={
            "command_type": "ChangeTeacher",
            "expected_revision": version["revision"],
            "payload": {"entry_id": entry["id"], "teacher_id": wrong_id},
            "idempotency_key": str(uuid4()),
            "allow_conflicting_draft": True,
        },
    )
    assert response.status_code == 409
    assert response.json()["code"] == "teacher.subject_mismatch"
    response = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        headers={**headers(csrf), "Idempotency-Key": str(uuid4())},
        json={
            "command_type": "ChangeTeacher",
            "expected_revision": version["revision"],
            "payload": {"entry_id": entry["id"], "teacher_id": proper_id},
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        record = db.get(ScheduleVersion, version["id"])
        db.get(ScheduleEntry, entry["id"]).teacher_id = wrong_id
        result = validate_version(db, record.school_id, record.id)
        assert any(issue["code"] == "teacher.subject_mismatch" for issue in result["issues"])
        # Isolate the qualification check from earlier suite publications.
        for published in db.scalars(
            select(ScheduleVersion).where(ScheduleVersion.state == "published")
        ):
            published.state = "archived"
        db.flush()
        with pytest.raises(DomainError) as caught:
            publish_version(
                db,
                school_id=record.school_id,
                version_id=record.id,
                actor_id=record.created_by,
                name="资格检查",
                expected_revision=record.revision,
                effective_from=date(2026, 9, 1),
                effective_to=date(2027, 1, 31),
            )
        assert caught.value.code == "schedule.validation_failed"
        db.rollback()


def _create_completed_version(client: TestClient, csrf: str) -> dict:
    term = client.get("/api/v1/terms").json()[0]
    plan = client.post(
        "/api/v1/schedule-plans",
        headers=headers(csrf),
        json={
            "term_id": term["id"],
            "name": f"局部重排回归-{uuid4().hex[:8]}",
            "scope": {"type": "grade", "grades": ["高一"]},
            "profile": "balanced",
        },
    )
    assert plan.status_code == 200, plan.text
    created = client.post(
        f"/api/v1/schedule-jobs?plan_id={plan.json()['id']}",
        headers={**headers(csrf), "Idempotency-Key": f"workbench-{uuid4()}"},
    )
    assert created.status_code == 200, created.text
    completed = client.get(f"/api/v1/schedule-jobs/{created.json()['id']}")
    assert completed.status_code == 200, completed.text
    job = completed.json()
    assert job["status"] == "completed", job
    assert job["result_version_id"]
    version = client.get(f"/api/v1/schedule-versions/{job['result_version_id']}")
    assert version.status_code == 200, version.text
    return version.json()


class FakeEntry:
    """Minimal stand-in for ScheduleEntry; the helpers only read these fields."""

    def __init__(
        self,
        entry_id: str,
        *,
        requirement_id: str = "",
        target_id: str = "",
        teacher_id: str = "",
        room_id: str | None = None,
        walking_group_id: str | None = None,
        occurrence: int = 0,
        day: int = 0,
    ) -> None:
        self.id = entry_id
        self.requirement_id = requirement_id or f"req-{entry_id}"
        self.target_id = target_id or f"class-{entry_id}"
        self.teacher_id = teacher_id or f"teacher-{entry_id}"
        self.room_id = room_id
        self.walking_group_id = walking_group_id
        self.occurrence = occurrence
        self.day = day


def test_local_scope_seeds_select_the_requested_object() -> None:
    entries = [
        FakeEntry("a", target_id="c1", teacher_id="t1"),
        FakeEntry("b", target_id="c2", teacher_id="t1"),
        FakeEntry("c", target_id="c1", teacher_id="t2", walking_group_id="g1"),
    ]
    assert [e.id for e in _entries_in_local_scope(entries, "class", "c1")] == ["a", "c"]
    assert [e.id for e in _entries_in_local_scope(entries, "teacher", "t1")] == ["a", "b"]
    assert [e.id for e in _entries_in_local_scope(entries, "walking_group", "g1")] == ["c"]
    assert [e.id for e in _entries_in_local_scope(entries, "day", "0")] == ["a", "b", "c"]
    assert _entries_in_local_scope(entries, "unknown", "x") == []


def test_scope_expands_to_whole_requirements_and_walking_groups() -> None:
    entries = [
        FakeEntry("a", requirement_id="r1"),
        FakeEntry("b", requirement_id="r1"),  # another occurrence of the same requirement
        FakeEntry("c", requirement_id="r2", walking_group_id="g1", occurrence=0),
        FakeEntry("d", requirement_id="r3", walking_group_id="g1", occurrence=0),
        FakeEntry("e", requirement_id="r4"),  # unrelated
    ]
    seeds = [entries[0], entries[2]]
    effective, reasons = _expand_local_scope(entries, seeds)
    assert {e.id for e in effective} == {"a", "b", "c", "d"}
    assert "同一课程需求的其他课次一并调整" in reasons
    assert "同步走班组的其他教学班一并调整" in reasons


def test_scope_expansion_is_reported_as_not_expanded_when_nothing_is_added() -> None:
    entries = [FakeEntry("a"), FakeEntry("b")]
    effective, reasons = _expand_local_scope(entries, [entries[0]])
    assert {e.id for e in effective} == {"a"}
    assert reasons == []


def test_active_jobs_endpoint_lists_nothing_for_a_quiet_term(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    term_id = client.get("/api/v1/terms").json()[0]["id"]
    response = client.get(f"/api/v1/schedule-jobs?term_id={term_id}", headers=headers(csrf))
    assert response.status_code == 200
    assert response.json() == []


def test_sse_endpoint_reports_a_missing_job(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    response = client.get(
        "/api/v1/schedule-jobs/does-not-exist/events?last_sequence=7",
        headers=headers(csrf),
    )
    assert response.status_code == 404


def test_base_data_record_can_be_created_and_deleted(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    created = client.post(
        "/api/v1/rooms",
        headers=headers(csrf),
        json={"name": "临时教室-删除用例", "room_type": "普通教室", "capacity": 30},
    )
    assert created.status_code == 200, created.text
    room_id = created.json()["id"]

    deleted = client.delete(f"/api/v1/rooms/{room_id}", headers=headers(csrf))
    assert deleted.status_code == 204

    again = client.delete(f"/api/v1/rooms/{room_id}", headers=headers(csrf))
    assert again.status_code == 404


def test_deleting_a_referenced_record_is_refused_not_cascaded(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    term_id = client.get("/api/v1/terms").json()[0]["id"]
    # Build a throwaway class plus a student that needs it, so the refusal can be
    # observed without touching records other tests depend on.
    klass = client.post(
        "/api/v1/admin-classes",
        headers=headers(csrf),
        json={
            "term_id": term_id,
            "name": "临时班-引用用例",
            "grade": "高一",
            "class_type": "普通班",
        },
    ).json()
    student = client.post(
        "/api/v1/students",
        headers=headers(csrf),
        json={
            "student_no": "TMP-DELETE-1",
            "name": "临时学生",
            "admin_class_id": klass["id"],
            "selection": ["PHY", "CHEM", "BIO"],
        },
    ).json()

    response = client.delete(f"/api/v1/admin-classes/{klass['id']}", headers=headers(csrf))
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "entity.in_use"

    # The record survives, and becomes deletable once nothing references it.
    remaining = [item["id"] for item in client.get("/api/v1/admin-classes").json()]
    assert klass["id"] in remaining
    client.delete(f"/api/v1/students/{student['id']}", headers=headers(csrf))
    assert (
        client.delete(f"/api/v1/admin-classes/{klass['id']}", headers=headers(csrf)).status_code
        == 204
    )


def test_base_data_edit_uses_optimistic_revision(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    created = client.post(
        "/api/v1/rooms",
        headers=headers(csrf),
        json={"name": "临时教室-编辑用例", "room_type": "普通教室", "capacity": 30},
    )
    room = created.json()

    updated = client.patch(
        f"/api/v1/rooms/{room['id']}",
        headers=headers(csrf),
        json={"expected_revision": room["revision"], "changes": {"capacity": 44}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["capacity"] == 44

    # A stale revision must be rejected rather than silently overwriting.
    stale = client.patch(
        f"/api/v1/rooms/{room['id']}",
        headers=headers(csrf),
        json={"expected_revision": room["revision"], "changes": {"capacity": 12}},
    )
    assert stale.status_code == 409

    client.delete(f"/api/v1/rooms/{room['id']}", headers=headers(csrf))


# --- move preview: version binding and swap target ---------------------------


def _usable_periods(db: object, term_id: str, count: int) -> list:
    """Periods a single lesson may start in, from one profile.

    `period_coverage` refuses periods whose start_mode is not "any", so the
    fixture must pick from that subset or nothing lines up.
    """
    from collections import defaultdict

    from sqlalchemy import select

    from backend.infrastructure.models import Period

    rows = list(
        db.scalars(  # type: ignore[attr-defined]
            select(Period)
            .where(Period.term_id == term_id, Period.start_mode == "any")
            .order_by(Period.profile_key, Period.sequence)
        )
    )
    grouped: dict[str, list] = defaultdict(list)
    for row in rows:
        grouped[row.profile_key].append(row)
    for group in grouped.values():
        if len(group) >= count:
            return group[:count]
    raise AssertionError(
        f"作息中没有 {count} 个可起排节次；各作息可用节次为 "
        f"{ {key: len(value) for key, value in grouped.items()} }"
    )


def _build_version(db: object) -> tuple[str, int, tuple[str, str]]:
    """A tiny editing version with two courses sharing the target slot.

    SQLite runs with foreign keys enabled, so every entry points at a real
    course requirement.
    """
    from sqlalchemy import select

    from backend.infrastructure.models import (
        AdminClass,
        CourseRequirement,
        ScheduleEntry,
        ScheduleVersion,
        Subject,
        Teacher,
        Term,
        User,
    )

    term = db.scalar(select(Term))  # type: ignore[attr-defined]
    user = db.scalar(select(User))  # type: ignore[attr-defined]
    teachers = list(db.scalars(select(Teacher).limit(3)))  # type: ignore[attr-defined]
    periods = _usable_periods(db, term.id, 2)
    assert len(teachers) >= 3, f"需要至少 3 名教师，实际 {len(teachers)}"
    assert len(periods) >= 2, f"需要至少 2 个可起排节次，实际 {len(periods)}"

    # Own classes, so the fixture does not depend on what other test modules did.
    # The suite shares one database, so names must be unique per call.
    suffix = uuid4().hex[:6]
    classes = []
    for index in range(3):
        admin_class = AdminClass(
            school_id=term.school_id,
            term_id=term.id,
            name=f"预览用例班{suffix}-{index + 1}",
            grade="高一",
        )
        db.add(admin_class)  # type: ignore[attr-defined]
        classes.append(admin_class)
    db.flush()  # type: ignore[attr-defined]

    version = ScheduleVersion(
        school_id=term.school_id,
        term_id=term.id,
        name="预览绑定用例",
        state="editing",
        created_by=user.id,
    )
    db.add(version)  # type: ignore[attr-defined]
    requirements = []
    for index in range(3):
        requirement = CourseRequirement(
            school_id=term.school_id,
            term_id=term.id,
            subject_id=db.scalar(
                select(Subject.id).where(
                    Subject.code == teachers[index if index != 1 else 0].subject_code
                )
            ),
            target_type="admin_class",
            target_id=classes[index].id,
            teacher_id=teachers[index if index != 1 else 0].id,
            weekly_lessons=1,
            duration=1,
        )
        db.add(requirement)  # type: ignore[attr-defined]
        requirements.append(requirement)
    db.flush()  # type: ignore[attr-defined]

    def entry(requirement: object, period_id: str) -> ScheduleEntry:
        return ScheduleEntry(
            school_id=term.school_id,
            version_id=version.id,
            requirement_id=requirement.id,  # type: ignore[attr-defined]
            occurrence=0,
            day=0,
            period_id=period_id,
            teacher_id=requirement.teacher_id,  # type: ignore[attr-defined]
            target_type="admin_class",
            target_id=requirement.target_id,  # type: ignore[attr-defined]
            duration=1,
        )

    # First requirement sits alone; the other two already share the target period,
    # and one of them also shares the moving course's teacher.
    moving = entry(requirements[0], periods[0].id)
    occupant_one = entry(requirements[1], periods[1].id)
    occupant_two = entry(requirements[2], periods[1].id)
    db.add_all([moving, occupant_one, occupant_two])  # type: ignore[attr-defined]
    db.flush()  # type: ignore[attr-defined]
    return version.id, version.revision, (moving.id, periods[1].id)


def test_move_preview_rejects_a_stale_revision(
    admin_client: tuple[TestClient, str],
) -> None:
    from backend.infrastructure.database import SessionLocal

    client, csrf = admin_client
    with SessionLocal() as db:
        version_id, revision, (entry_id, period_id) = _build_version(db)
        db.commit()

    stale = client.post(
        f"/api/v1/schedule-versions/{version_id}/move-preview",
        headers=headers(csrf),
        json={
            "entry_id": entry_id,
            "day": 0,
            "period_id": period_id,
            "expected_revision": revision + 5,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "schedule.revision_conflict"

    fresh = client.post(
        f"/api/v1/schedule-versions/{version_id}/move-preview",
        headers=headers(csrf),
        json={
            "entry_id": entry_id,
            "day": 0,
            "period_id": period_id,
            "expected_revision": revision,
        },
    )
    assert fresh.status_code == 200, fresh.text


def test_move_preview_lists_every_occupant_and_demands_a_choice(
    admin_client: tuple[TestClient, str],
) -> None:
    from backend.infrastructure.database import SessionLocal

    client, csrf = admin_client
    with SessionLocal() as db:
        version_id, revision, (entry_id, period_id) = _build_version(db)
        db.commit()

    response = client.post(
        f"/api/v1/schedule-versions/{version_id}/move-preview",
        headers=headers(csrf),
        json={
            "entry_id": entry_id,
            "day": 0,
            "period_id": period_id,
            "expected_revision": revision,
        },
    )
    body = response.json()
    assert body["revision"] == revision
    # Two courses sit in the target slot, so the operator must choose.
    assert len(body["occupants"]) == 2
    assert body["requires_swap_choice"] is True
    assert {item["entry_id"] for item in body["occupants"]} == {
        entry["entry_id"] for entry in body["occupants"]
    }
    assert all(item["duration"] == 1 for item in body["occupants"])


def test_move_preview_does_not_demand_a_choice_when_the_slot_is_clear(
    admin_client: tuple[TestClient, str],
) -> None:

    from backend.infrastructure.database import SessionLocal
    from backend.infrastructure.models import ScheduleVersion

    client, csrf = admin_client
    with SessionLocal() as db:
        version_id, revision, (entry_id, _) = _build_version(db)
        version = db.get(ScheduleVersion, version_id)
        db.commit()
        # Day 4 carries no courses at all, so the same period there is clear.
        empty_period_id = _usable_periods(db, version.term_id, 1)[0].id

    response = client.post(
        f"/api/v1/schedule-versions/{version_id}/move-preview",
        headers=headers(csrf),
        json={
            "entry_id": entry_id,
            "day": 4,
            "period_id": empty_period_id,
            "expected_revision": revision,
        },
    )
    body = response.json()
    assert body["occupants"] == []
    assert body["requires_swap_choice"] is False


def test_admin_local_replan_rejects_an_empty_seed_scope(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    version = _create_completed_version(client, csrf)
    payload = {
        "scope": "teacher",
        "object_id": f"missing-teacher-{uuid4()}",
        "expected_revision": version["revision"],
    }

    preview = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan-preview",
        headers=headers(csrf),
        json=payload,
    )
    assert preview.status_code == 409
    assert preview.json()["code"] == "schedule.local_scope_empty"

    execute = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan",
        headers={**headers(csrf), "Idempotency-Key": f"empty-{uuid4()}"},
        json=payload,
    )
    assert execute.status_code == 409
    assert execute.json()["code"] == "schedule.local_scope_empty"


def test_local_replan_preserves_locked_and_out_of_scope_entries(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    version = _create_completed_version(client, csrf)
    with SessionLocal() as db:
        version_record = db.get(ScheduleVersion, version["id"])
        assert version_record is not None
        entry_record = db.get(ScheduleEntry, version["entries"][0]["id"])
        assert entry_record is not None
        extra_teacher = Teacher(
            school_id=version_record.school_id,
            employee_no=f"LOCAL-{uuid4().hex[:8]}",
            name="局部重排锁定教师",
            subject_code=db.get(
                Subject, db.get(CourseRequirement, entry_record.requirement_id).subject_id
            ).code,
            weekly_capacity=1,
        )
        extra_room = Room(
            school_id=version_record.school_id,
            name=f"局部重排锁定教室-{uuid4().hex[:6]}",
            room_type="普通教室",
            capacity=100,
        )
        db.add_all([extra_teacher, extra_room])
        db.flush()
        entry_record.teacher_id = extra_teacher.id
        entry_record.room_id = extra_room.id
        entry_record.revision += 1
        version_record.revision += 1
        db.commit()
    version = client.get(f"/api/v1/schedule-versions/{version['id']}").json()
    entries = version["entries"]
    selected_teacher = entries[0]["teacher_id"]
    original = {
        (entry["requirement_id"], entry["occurrence"]): (
            entry["day"],
            entry["period_id"],
            entry["teacher_id"],
            entry["room_id"],
            entry["locked"],
        )
        for entry in entries
    }
    locked_entry = entries[0]
    lock = client.post(
        f"/api/v1/schedule-versions/{version['id']}/commands",
        headers={**headers(csrf), "Idempotency-Key": f"lock-{uuid4()}"},
        json={
            "command_type": "LockSession",
            "expected_revision": version["revision"],
            "payload": {"entry_id": locked_entry["id"]},
            "idempotency_key": f"lock-command-{uuid4()}",
        },
    )
    assert lock.status_code == 200, lock.text
    locked_version = client.get(f"/api/v1/schedule-versions/{version['id']}").json()
    selected_requirement_ids = {
        entry["requirement_id"] for entry in entries if entry["teacher_id"] == selected_teacher
    }
    selected_keys = {
        (entry["requirement_id"], entry["occurrence"])
        for entry in entries
        if entry["requirement_id"] in selected_requirement_ids
    }
    preview = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan-preview",
        headers=headers(csrf),
        json={
            "scope": "teacher",
            "object_id": selected_teacher,
            "expected_revision": locked_version["revision"],
        },
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["impact"]["unchanged_courses"] == len(entries) - len(selected_keys)

    created = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan",
        headers={**headers(csrf), "Idempotency-Key": f"local-{uuid4()}"},
        json={
            "scope": "teacher",
            "object_id": selected_teacher,
            "expected_revision": locked_version["revision"],
        },
    )
    assert created.status_code == 200, created.text
    completed = client.get(f"/api/v1/schedule-jobs/{created.json()['id']}").json()
    assert completed["status"] == "completed", completed
    result = client.get(f"/api/v1/schedule-versions/{completed['result_version_id']}")
    assert result.status_code == 200, result.text
    result_body = result.json()
    assert result_body["parent_version_id"] == version["id"]
    actual = {
        (entry["requirement_id"], entry["occurrence"]): (
            entry["day"],
            entry["period_id"],
            entry["teacher_id"],
            entry["room_id"],
            entry["locked"],
        )
        for entry in result_body["entries"]
    }
    assert set(actual) == set(original)
    for key in set(original) - selected_keys:
        assert actual[key] == original[key]
    locked_key = (locked_entry["requirement_id"], locked_entry["occurrence"])
    assert actual[locked_key][:4] == original[locked_key][:4]
    assert actual[locked_key][4] is True


def test_restricted_version_response_filters_activities_and_adds_safe_names(
    admin_client: tuple[TestClient, str],
) -> None:
    client, csrf = admin_client
    version = _create_completed_version(client, csrf)
    entry = version["entries"][0]
    with SessionLocal() as db:
        version_record = db.get(ScheduleVersion, version["id"])
        assert version_record is not None
        version_record.state = "published"
        snapshot = db.get(ScheduleSnapshot, version_record.snapshot_id)
        assert snapshot is not None
        first_slot = snapshot.payload["slots"][0]["key"]
        hidden_target_id = f"hidden-{uuid4()}"
        payload = dict(snapshot.payload)
        payload["activities"] = [
            {
                "id": "visible-to-teacher",
                "name": "本人可见活动",
                "slots": [first_slot],
                "display_mode": "visible",
                "scope": {
                    "type": "class",
                    "target_ids": [entry["target_id"], hidden_target_id],
                },
            },
            {
                "id": "hidden-from-teacher",
                "name": "其他班活动",
                "slots": [first_slot],
                "display_mode": "visible",
                "scope": {"type": "class", "target_ids": [hidden_target_id]},
            },
        ]
        snapshot.payload = payload
        teacher = db.scalar(select(User).where(User.username == "admin"))
        assert teacher is not None
        teacher_id = entry["teacher_id"]
        username = f"workbench-teacher-{uuid4().hex[:8]}"
        from backend.infrastructure.models import AccountRole

        restricted = AccountRole(
            school_id=teacher.school_id,
            name=f"仅本人-{uuid4().hex[:8]}",
            base_role="teacher",
            permissions=["schedule.view.own"],
            built_in=False,
        )
        db.add(restricted)
        db.flush()
        db.add(
            User(
                school_id=teacher.school_id,
                username=username,
                display_name="只读教师",
                role_id=restricted.id,
                role="teacher",
                password_hash=hash_password("teacher-password"),
                teacher_id=teacher_id,
            )
        )
        db.commit()

    logged_in = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": "teacher-password",
            "school_id": teacher.school_id,
        },
    )
    assert logged_in.status_code == 200, logged_in.text
    response = client.get(f"/api/v1/schedule-versions/{version['id']}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["entries"]
    assert {item["teacher_id"] for item in body["entries"]} == {teacher_id}
    assert all(item["teacher_name"] for item in body["entries"])
    assert all(item["target_name"] for item in body["entries"])
    assert {item["id"] for item in body["activities"]} == {"visible-to-teacher:" + first_slot}
    assert body["activities"][0]["target_ids"] == [entry["target_id"]]

    # Restore the module's administrator session for following tests.
    restored = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123", "school_id": teacher.school_id},
    )
    assert restored.status_code == 200


def test_grade_scheduler_cannot_replan_a_partially_visible_version(
    admin_client: tuple[TestClient, str],
) -> None:
    client, _ = admin_client
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert admin_login.status_code == 200, admin_login.text
    csrf = admin_login.json()["csrf_token"]
    version = _create_completed_version(client, csrf)
    visible_entry = version["entries"][0]
    with SessionLocal() as db:
        version_record = db.get(ScheduleVersion, version["id"])
        assert version_record is not None
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        hidden_class = AdminClass(
            school_id=version_record.school_id,
            term_id=version_record.term_id,
            name=f"局部重排隐藏班-{uuid4().hex[:8]}",
            grade="高二",
            class_type="普通班",
            student_count=0,
        )
        db.add(hidden_class)
        db.flush()
        db.add(
            ScheduleEntry(
                school_id=version_record.school_id,
                version_id=version_record.id,
                requirement_id=visible_entry["requirement_id"],
                occurrence=99,
                day=visible_entry["day"],
                period_id=visible_entry["period_id"],
                teacher_id=visible_entry["teacher_id"],
                target_type="admin_class",
                target_id=hidden_class.id,
                room_id=visible_entry["room_id"],
                walking_group_id=visible_entry["walking_group_id"],
                duration=visible_entry["duration"],
            )
        )
        username = f"grade-local-{uuid4().hex[:8]}"
        db.add(
            User(
                school_id=admin.school_id,
                username=username,
                display_name="局部重排年级权限测试",
                role="grade_scheduler",
                grade_scope=["高一"],
                password_hash=hash_password("grade-password"),
            )
        )
        db.commit()

    login = client.post(
        "/api/v1/auth/login",
        json={
            "username": username,
            "password": "grade-password",
            "school_id": admin.school_id,
        },
    )
    assert login.status_code == 200, login.text
    grade_csrf = login.json()["csrf_token"]
    payload = {
        "scope": "teacher",
        "object_id": visible_entry["teacher_id"],
        "expected_revision": version["revision"],
    }
    preview = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan-preview",
        headers={"X-CSRF-Token": grade_csrf},
        json=payload,
    )
    assert preview.status_code == 403
    assert preview.json()["code"] == "auth.grade_forbidden"

    execute = client.post(
        f"/api/v1/schedule-versions/{version['id']}/local-replan",
        headers={
            "X-CSRF-Token": grade_csrf,
            "Idempotency-Key": f"grade-local-{uuid4()}",
        },
        json=payload,
    )
    assert execute.status_code == 403
    assert execute.json()["code"] == "auth.grade_forbidden"

    restored = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123", "school_id": admin.school_id},
    )
    assert restored.status_code == 200
