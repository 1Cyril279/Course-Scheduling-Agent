"""Parsing, validation and transaction behaviour for CSV roster import."""

from __future__ import annotations

import csv
import hashlib
import io
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import AdminClass, CourseRequirement, Subject, Teacher
from backend.modules.imports.normalization import (
    parse_boolean,
    parse_non_negative_int,
    resolve_slots,
    split_list,
    subject_code,
)
from backend.services.tabular import parse_tabular
from backend.shared.errors import DomainError
from tests.conftest import write_headers

# The rosters live beside the repository; override for other checkouts.
REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("E2E_DATA_DIR") or REPO_ROOT / "examples/school_data")

# Pinned so a changed source file fails instead of silently re-baselining.
EXPECTED = {
    "students.csv": (
        "6c06d4bb770caf0e8e8c13ec98d92984b8404c4c5710cf6e80c041291e0f71fc",
        1761,
    ),
    "teachers.csv": (
        "1d792aa2d1ba4e77af69568cfed9837f00efdc3cc0a2dbc4c4ee60578fc94dd3",
        112,
    ),
}


def _source(name: str) -> bytes:
    path = DATA_DIR / name
    if not path.exists():
        pytest.skip(f"原始名单不在 {DATA_DIR}")
    content = path.read_bytes()
    digest, _ = EXPECTED[name]
    assert hashlib.sha256(content).hexdigest() == digest, f"{name} 摘要已变化"
    return content


def _upload(
    client: TestClient,
    csrf: str,
    term_id: str,
    import_type: str,
    content: bytes,
    filename: str,
    **extra: str,
) -> dict:
    response = client.post(
        "/api/v1/imports",
        headers=write_headers(csrf),
        data={"term_id": term_id, "import_type": import_type, **extra},
        files={"file": (filename, content, "text/csv")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _term(client: TestClient) -> str:
    return client.get("/api/v1/terms").json()[0]["id"]


# --- parsing -----------------------------------------------------------------


def test_parses_the_original_rosters_row_for_row() -> None:
    for name, (_, rows) in EXPECTED.items():
        table = parse_tabular(_source(name), name)
        assert len(table.rows) == rows
        assert table.encoding == "utf-8"
        # Original file line numbers are preserved (header is line 1).
        assert [row["__row__"] for row in table.rows] == list(range(2, rows + 2))


def test_strips_utf8_bom() -> None:
    table = parse_tabular("﻿a,b\n1,2\n".encode(), "x.csv")
    assert table.headers == ("a", "b")
    assert table.rows[0]["a"] == "1"


def test_non_utf8_requires_an_explicit_encoding() -> None:
    content = "学号,姓名\nS1,张三\n".encode("gb18030")
    with pytest.raises(DomainError) as raised:
        parse_tabular(content, "x.csv")
    assert raised.value.code == "import.encoding_required"
    # Naming the encoding explicitly succeeds and round-trips the text.
    table = parse_tabular(content, "x.csv", encoding="gb18030")
    assert table.headers == ("学号", "姓名")
    assert table.rows[0]["姓名"] == "张三"


def test_rejects_an_unsupported_encoding_name() -> None:
    with pytest.raises(DomainError) as raised:
        parse_tabular(b"a,b\n1,2\n", "x.csv", encoding="latin-1")
    assert raised.value.code == "import.encoding_unsupported"


def test_rejects_duplicate_headers() -> None:
    with pytest.raises(DomainError) as raised:
        parse_tabular(b"a,b,a\n1,2,3\n", "x.csv")
    assert raised.value.code == "import.duplicate_header"


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"", "import.empty"),
        (b"a,b\n", "import.empty"),
        (b"a,b\n\n\n", "import.empty"),
    ],
)
def test_rejects_empty_files(content: bytes, code: str) -> None:
    with pytest.raises(DomainError) as raised:
        parse_tabular(content, "x.csv")
    assert raised.value.code == code


def test_rejects_unsupported_file_types() -> None:
    with pytest.raises(DomainError) as raised:
        parse_tabular(b"x", "teachers.pdf")
    assert raised.value.code == "import.file_type"


def test_handles_quotes_embedded_delimiters_and_blank_lines() -> None:
    table = parse_tabular(b'a,b\n"x,1","line\nbreak"\n\n\n3,4\n', "x.csv")
    assert table.rows[0]["b"] == "line\nbreak"
    assert [row["__row__"] for row in table.rows] == [2, 5]


def test_reports_ragged_rows_and_unnamed_columns() -> None:
    table = parse_tabular(b"a,b\n1,2,3\n4\n", "x.csv")
    assert table.overflow_rows == (2,)
    assert table.short_rows == (3,)
    unnamed = parse_tabular(b"a,,c\n1,2,3\n", "x.csv")
    assert unnamed.unnamed_columns == (2,)
    assert unnamed.headers == ("a", "c")


def test_rejects_malformed_csv_quotes() -> None:
    with pytest.raises(DomainError) as raised:
        parse_tabular(b'a,b\n"unterminated,2\n', "x.csv")
    assert raised.value.code == "import.invalid_file"


def test_parses_xlsx_identically(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["学号", "姓名"])
    sheet.append(["S1", "张三"])
    path = tmp_path / "roster.xlsx"
    workbook.save(path)
    table = parse_tabular(path.read_bytes(), "roster.xlsx")
    assert table.headers == ("学号", "姓名")
    assert table.rows == [{"__row__": 2, "学号": "S1", "姓名": "张三"}]


# --- normalization ------------------------------------------------------------


def _slots(days: range = range(5)) -> list[dict]:
    """A weekday bell schedule: 早自习 plus 12 lessons, for each teaching day."""
    lessons = [
        "上午第1节",
        "上午第2节",
        "上午第3节",
        "上午第4节",
        "上午第5节",
        "下午第1节",
        "下午第2节",
        "下午第3节",
        "下午第4节",
        "晚自习第1节",
        "晚自习第2节",
        "晚自习第3节",
    ]
    slots: list[dict] = []
    for day in days:
        slots.append({"day": day, "sequence": 1, "kind": "study", "name": "早自习"})
        slots += [
            {"day": day, "sequence": index + 2, "kind": "lesson", "name": name}
            for index, name in enumerate(lessons)
        ]
    return slots


def test_slot_notation_resolves_to_internal_keys() -> None:
    resolution = resolve_slots(["周一-1", "周二-4", "周五-8"], _slots())
    assert resolution.unresolved == {}
    # Lesson N maps to sequence N+1 because 早自习 occupies sequence 1.
    assert resolution.resolved == {"周一-1": "0:2", "周二-4": "1:5", "周五-8": "4:9"}


def test_slot_notation_reports_unusable_values() -> None:
    resolution = resolve_slots(["周一-99", "周一-0", "周八-1", "abc"], _slots())
    assert resolution.resolved == {}
    assert set(resolution.unresolved.values()) == {
        "slot.out_of_range",
        "slot.unknown_day",
        "slot.invalid_format",
    }


def test_internal_slot_keys_are_accepted_for_round_trips() -> None:
    assert resolve_slots(["0:5"], _slots()).resolved == {"0:5": "0:5"}
    assert resolve_slots(["0:99"], _slots()).unresolved == {"0:99": "slot.unknown_period"}


def test_all_fourteen_subjects_map_to_canonical_codes() -> None:
    expected = {
        "语文": "CHN",
        "数学": "MATH",
        "英语": "ENG",
        "物理": "PHY",
        "化学": "CHEM",
        "生物": "BIO",
        "政治": "POL",
        "历史": "HIST",
        "地理": "GEO",
        "体育": "PE",
        "音乐": "MUS",
        "美术": "ART",
        "信息技术": "IT",
        "通用技术": "GT",
    }
    assert {name: subject_code(name)[0] for name in expected} == expected
    # Canonical codes are accepted directly (AI datasets and exports use them).
    assert subject_code("MATH") == ("MATH", "数学")


def test_unknown_subject_is_reported_not_guessed() -> None:
    code, name = subject_code("劳动")
    assert code is None
    assert name == "劳动"


def test_boolean_and_integer_parsing_rejects_junk() -> None:
    assert parse_boolean("1") is True
    assert parse_boolean("否") is False
    assert parse_boolean("也许") is None
    assert parse_non_negative_int("4") == 4
    assert parse_non_negative_int("-1") is None
    assert parse_non_negative_int("4.5") is None
    assert parse_non_negative_int("abc") is None


def test_split_list_accepts_text_and_json_arrays() -> None:
    assert split_list("周二-4;周五-2") == ["周二-4", "周五-2"]
    assert split_list(["周二-4", "周五-2"]) == ["周二-4", "周五-2"]
    assert split_list([]) == []
    assert split_list(None) == []


# --- validation through the API ----------------------------------------------


def test_original_roster_validates(item_client: tuple[TestClient, str, str]) -> None:
    client, csrf, term_id = item_client
    teachers = _upload(client, csrf, term_id, "teachers", _source("teachers.csv"), "teachers.csv")
    assert teachers["status"] == "validated"
    assert teachers["summary"]["rows"] == 112
    assert teachers["summary"]["errors"] == 0
    assert len(teachers["mapping"]) == 20
    assert teachers["unmapped_columns"] == []

    students = _upload(client, csrf, term_id, "students", _source("students.csv"), "students.csv")
    assert students["status"] == "validated"
    assert students["summary"]["rows"] == 1761
    assert students["summary"]["errors"] == 0
    assert len(students["mapping"]) == 20
    # 39 admin classes are derived from the authoritative school roster.
    assert (
        students["summary"]["related"]["admin_classes"]["existing"]
        + (students["summary"]["related"]["admin_classes"]["create"])
        == 39
    )


def test_contradictory_selection_flags_are_rejected(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = (
        "student_id,student_name,admin_class,grade,first_choice,second_choice_1,"
        "second_choice_2,physics_selected,history_selected,chemistry_selected,"
        "biology_selected,politics_selected,geography_selected\n"
    )
    # Says 历史 first, but the 物理 flag is set: the two must agree.
    body = "S9001,甲,高一1班,高一,历史,政治,生物,1,0,0,1,1,0\n"
    result = _upload(client, csrf, term_id, "students", (header + body).encode(), "conflict.csv")
    assert result["status"] == "invalid"
    assert "selection.conflict" in {issue["code"] for issue in result["issues"]}


def test_selection_must_satisfy_the_three_plus_one_plus_two_rule(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = "student_id,student_name,admin_class,first_choice,second_choice_1\n"
    # Only one secondary subject instead of two.
    body = "S9002,乙,高一1班,物理,化学\n"
    result = _upload(client, csrf, term_id, "students", (header + body).encode(), "rule.csv")
    assert result["status"] == "invalid"
    assert "selection.rule" in {issue["code"] for issue in result["issues"]}


def test_ragged_rows_are_blocked_by_import_validation(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    result = _upload(
        client,
        csrf,
        term_id,
        "teachers",
        "teacher_id,teacher_name,subject\nT-RAGGED,甲,语文,extra\n".encode(),
        "ragged.csv",
    )
    assert result["status"] == "invalid"
    assert "file.row_overflow" in {issue["code"] for issue in result["issues"]}


def test_new_student_class_requires_one_consistent_grade(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = (
        "student_id,student_name,admin_class,grade,first_choice,second_choice_1,second_choice_2\n"
    )
    body = "S-GRADE-1,甲,审计新班,高一,物理,化学,生物\nS-GRADE-2,乙,审计新班,高二,物理,化学,生物\n"
    result = _upload(client, csrf, term_id, "students", (header + body).encode(), "mixed-grade.csv")
    assert result["status"] == "invalid"
    assert "class.grade_conflict" in {issue["code"] for issue in result["issues"]}


def test_new_student_class_cannot_omit_grade(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = "student_id,student_name,admin_class,first_choice,second_choice_1,second_choice_2\n"
    result = _upload(
        client,
        csrf,
        term_id,
        "students",
        (header + "S-GRADE-3,丙,审计无年级班,物理,化学,生物\n").encode(),
        "missing-grade.csv",
    )
    assert result["status"] == "invalid"
    assert "class.grade_required" in {issue["code"] for issue in result["issues"]}


def test_course_requirement_reimport_updates_instead_of_duplicating(
    authenticated_client: tuple[TestClient, str],
) -> None:
    client, csrf = authenticated_client
    term_id = _term(client)
    school_id = client.get("/api/v1/me").json()["school_id"]
    suffix = uuid4().hex[:8]
    teacher_no = f"REQ-{suffix}"
    class_name = f"审计课程班-{suffix}"
    with SessionLocal() as db:
        subject = db.scalar(select(Subject).where(Subject.school_id == school_id))
        assert subject is not None
        db.add(
            Teacher(
                school_id=school_id,
                employee_no=teacher_no,
                name="审计课程教师",
                subject_code=subject.code,
                weekly_capacity=16,
            )
        )
        db.add(
            AdminClass(
                school_id=school_id,
                term_id=term_id,
                name=class_name,
                grade="高一",
                class_type="普通班",
            )
        )
        db.commit()
    content = (
        "subject_code,target_type,target_name,teacher_no,weekly_lessons,duration\n"
        f"{subject.code},行政班,{class_name},{teacher_no},4,1\n"
    )
    first = _upload(client, csrf, term_id, "course_requirements", content.encode(), "req-1.csv")
    first_commit = client.post(
        f"/api/v1/imports/{first['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key=f"req-1-{suffix}"),
    )
    assert first_commit.status_code == 200, first_commit.text
    second_content = content.replace(",4,1\n", ",5,1\n")
    second = _upload(
        client, csrf, term_id, "course_requirements", second_content.encode(), "req-2.csv"
    )
    second_commit = client.post(
        f"/api/v1/imports/{second['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key=f"req-2-{suffix}"),
    )
    assert second_commit.status_code == 200, second_commit.text
    with SessionLocal() as db:
        requirements = list(
            db.scalars(
                select(CourseRequirement).where(
                    CourseRequirement.school_id == school_id,
                    CourseRequirement.term_id == term_id,
                    CourseRequirement.teacher_id
                    == db.scalar(
                        select(Teacher.id).where(
                            Teacher.school_id == school_id,
                            Teacher.employee_no == teacher_no,
                        )
                    ),
                )
            )
        )
        assert len(requirements) == 1
        assert requirements[0].weekly_lessons == 5


def test_illegal_numbers_and_booleans_are_rejected(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = "teacher_id,teacher_name,subject,max_daily_periods,allow_double_period\n"
    body = "T9001,丙,语文,-3,也许\n"
    result = _upload(client, csrf, term_id, "teachers", (header + body).encode(), "bad.csv")
    codes = {issue["code"] for issue in result["issues"]}
    assert result["status"] == "invalid"
    assert {"value.invalid_number", "value.invalid_boolean"} <= codes


def test_unresolvable_slots_are_rejected_with_the_row_and_column(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = "teacher_id,teacher_name,subject,unavailable_slots\n"
    body = "T9002,丁,语文,周一-99\n"
    result = _upload(client, csrf, term_id, "teachers", (header + body).encode(), "slots.csv")
    assert result["status"] == "invalid"
    issue = next(item for item in result["issues"] if item["code"].startswith("slot."))
    assert issue["row_number"] == 2
    assert issue["field"] == "unavailable_slots"


def test_duplicate_identifiers_are_rejected(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    header = "teacher_id,teacher_name,subject\n"
    body = "T9100,戊,语文\nT9100,己,数学\n"
    result = _upload(client, csrf, term_id, "teachers", (header + body).encode(), "dup.csv")
    assert result["status"] == "invalid"
    assert "value.duplicate" in {issue["code"] for issue in result["issues"]}


def test_missing_required_column_blocks_commit(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    result = _upload(
        client,
        csrf,
        term_id,
        "teachers",
        "teacher_name,subject\n张三,语文\n".encode(),
        "thin.csv",
    )
    assert result["status"] == "invalid"
    assert [issue["code"] for issue in result["issues"]] == ["mapping.required"]
    blocked = client.post(
        f"/api/v1/imports/{result['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key="blocked-1"),
    )
    assert blocked.status_code == 409


def test_mapping_fix_then_revalidate_then_commit(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    # `工号` is a known alias, the unrecognized header is not — fix it by mapping.
    result = _upload(
        client,
        csrf,
        term_id,
        "teachers",
        "编号,姓名,学科\nT9200,庚,语文\n".encode(),
        "remap.csv",
    )
    assert result["status"] == "invalid"
    assert "employee_no" not in result["mapping"].values()

    fixed = client.post(
        f"/api/v1/imports/{result['batch_id']}/mapping",
        headers=write_headers(csrf),
        json={"mapping": {"编号": "employee_no", "姓名": "name", "学科": "subject_code"}},
    )
    assert fixed.status_code == 200
    assert fixed.json()["status"] == "validated"

    issues = client.get(f"/api/v1/imports/{result['batch_id']}/issues", headers=write_headers(csrf))
    assert issues.status_code == 200
    assert issues.json()["status"] == "validated"

    committed = client.post(
        f"/api/v1/imports/{result['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key="remap-1", confirm_pending=True),
    )
    assert committed.status_code == 200
    assert committed.json()["status"] == "committed"
    assert committed.json()["summary"]["created"] == 1


def test_commit_is_idempotent_for_the_same_key(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    result = _upload(
        client,
        csrf,
        term_id,
        "teachers",
        "teacher_id,teacher_name,subject\nT9300,辛,语文\n".encode(),
        "idem.csv",
    )
    key = "idem-key-1"
    first = client.post(
        f"/api/v1/imports/{result['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key=key, confirm_pending=True),
    )
    assert first.status_code == 200
    replay = client.post(
        f"/api/v1/imports/{result['batch_id']}/commit",
        headers=write_headers(csrf, idempotency_key=key, confirm_pending=True),
    )
    assert replay.status_code == 200
    assert replay.json()["batch_id"] == first.json()["batch_id"]


def test_import_metadata_survives_revalidation(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    result = _upload(
        client,
        csrf,
        term_id,
        "teachers",
        "teacher_id,teacher_name,subject\nT9400,壬,语文\n".encode(),
        "meta.csv",
    )
    assert result["headers"] == ["teacher_id", "teacher_name", "subject"]
    again = client.post(
        f"/api/v1/imports/{result['batch_id']}/validate", headers=write_headers(csrf)
    )
    assert again.json()["headers"] == result["headers"]
    assert again.json()["summary"]["source"]["encoding"] == "utf-8"


def test_unsupported_upload_type_is_rejected_by_the_route(
    item_client: tuple[TestClient, str, str],
) -> None:
    client, csrf, term_id = item_client
    response = client.post(
        "/api/v1/imports",
        headers=write_headers(csrf),
        data={"term_id": term_id, "import_type": "teachers"},
        files={"file": ("teachers.pdf", b"x", "application/pdf")},
    )
    assert response.status_code == 400
    assert "xlsx" in response.text


@pytest.fixture(scope="module")
def item_client(authenticated_client: tuple[TestClient, str]) -> tuple[TestClient, str, str]:
    # Reuse the shared session: the CSRF token is bound to the session cookie, so
    # signing in again here would invalidate the token other test modules hold.
    client, csrf = authenticated_client
    return client, csrf, _term(client)


def test_csv_reader_matches_python_csv_module() -> None:
    """Guard the parser against disagreeing with the stdlib on the real file."""
    content = _source("teachers.csv").decode("utf-8-sig")
    expected = list(csv.DictReader(io.StringIO(content)))
    table = parse_tabular(_source("teachers.csv"), "teachers.csv")
    assert len(table.rows) == len(expected)
    for parsed, source in zip(table.rows, expected, strict=True):
        assert {key: value for key, value in parsed.items() if key != "__row__"} == source
