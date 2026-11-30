"""Exercise a real HTTPS deployment using an explicitly designated empty test school."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import ssl
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
from openpyxl import load_workbook
from pypdf import PdfReader

from scripts.bootstrap_school import read_password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("--school-id", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-test-writes", action="store_true", required=True)
    args = parser.parse_args()
    if not args.url.startswith("https://"):
        raise ValueError("HTTPS is required")
    password = read_password(args.password_file)
    args.output.mkdir(parents=True, exist_ok=True)
    report: dict = {"url": args.url, "school_id": args.school_id, "checks": {}}
    checks = report["checks"]
    with httpx.Client(
        base_url=args.url,
        verify=ssl.create_default_context(cafile=str(args.ca)),
        trust_env=False,
        timeout=180,
    ) as client:
        csrf = ""

        def request(method: str, path: str, **kwargs: object) -> httpx.Response:
            headers = {"X-CSRF-Token": csrf, "Idempotency-Key": uuid4().hex}
            response = client.request(method, path, headers=headers, **kwargs)
            assert response.status_code == 200, (method, path, response.status_code, response.text)
            return response

        def post(path: str, body: dict) -> dict:
            return request("POST", path, json=body).json()

        def poll(path: str) -> dict:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                result = request("GET", path).json()
                if result["status"] == "completed":
                    return result
                assert result["status"] not in {"failed", "cancelled"}, result
                time.sleep(1)
            raise TimeoutError(path)

        checks["frontend_https"] = "<html" in request("GET", "/").text.lower()
        assert checks["frontend_https"]
        assert request("GET", "/api/ready").json()["status"] == "ready"
        login = request(
            "POST",
            "/api/v1/auth/login",
            json={"school_id": args.school_id, "username": args.username, "password": password},
        )
        session_cookie = next(c for c in client.cookies.jar if c.name == "scheduler_session")
        assert session_cookie.secure and session_cookie.has_nonstandard_attr("HttpOnly")
        checks["secure_cookie"] = True
        csrf = login.json()["csrf_token"]
        if login.json()["must_change_password"]:
            assert client.get("/api/v1/terms").status_code == 403
            new_password = secrets.token_urlsafe(32)
            changed = post(
                "/api/v1/auth/password",
                {"current_password": password, "new_password": new_password},
            )
            csrf = changed["csrf_token"]
            # Retain the rotated test credential privately for subsequent fault drills.
            descriptor = os.open(args.password_file, os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w") as output:
                output.write(new_password)
            checks["forced_password_change"] = not changed["must_change_password"]
        assert request("GET", "/api/v1/terms").json() == [], "Use an empty test school"
        term = post(
            "/api/v1/terms",
            {
                "academic_year": "2026-2027",
                "semester": "HTTPS验收",
                "starts_on": "2026-09-01",
                "ends_on": "2027-01-31",
                "active": True,
            },
        )
        config = post(f"/api/v1/terms/{term['id']}/schedule-configs", {"name": "验收作息"})
        post(
            f"/api/v1/schedule-configs/{config['id']}/publish",
            {
                "expected_revision": config["revision"],
            },
        )
        subject = post("/api/v1/subjects", {"code": "MATH", "name": "验收课程"})
        room = post("/api/v1/rooms", {"name": "验收教室", "capacity": 40})
        classroom = post(
            "/api/v1/admin-classes",
            {
                "term_id": term["id"],
                "name": "验收班级",
                "grade": "高一",
                "fixed_room_id": room["id"],
                "student_count": 30,
            },
        )
        upload = (
            "teacher_id,teacher_name,subject,weekly_capacity\nACCEPT-001,验收教师,MATH,12\n"
        ).encode() + b"\n" * (1200 * 1024)
        batch = request(
            "POST",
            "/api/v1/imports",
            data={"term_id": term["id"], "import_type": "teachers"},
            files={"file": ("acceptance.csv", upload, "text/csv")},
        ).json()
        assert batch["status"] == "validated", batch
        committed = client.post(
            f"/api/v1/imports/{batch['batch_id']}/commit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": uuid4().hex,
                "X-Confirm-Pending": "true",
            },
        )
        assert committed.status_code == 200, committed.text
        teacher = next(
            t for t in request("GET", "/api/v1/teachers").json() if t["employee_no"] == "ACCEPT-001"
        )
        checks["import_above_1mib"] = {"bytes": len(upload), "status": "committed"}
        # Exceed the proxy limit; do not create an application-level import.
        oversized = client.post(
            "/api/v1/imports",
            headers={"X-CSRF-Token": csrf},
            content=b"x" * (61 * 1024 * 1024),
        )
        assert oversized.status_code == 413, oversized.text
        assert oversized.json()["code"] == "upload.too_large"
        checks["proxy_413_json"] = True
        post(
            "/api/v1/course-requirements",
            {
                "term_id": term["id"],
                "subject_id": subject["id"],
                "target_type": "admin_class",
                "target_id": classroom["id"],
                "teacher_id": teacher["id"],
                "room_id": room["id"],
                "weekly_lessons": 5,
            },
        )
        readiness = request("GET", f"/api/v1/terms/{term['id']}/readiness").json()
        assert readiness["can_schedule"], readiness
        plan = post(
            "/api/v1/schedule-plans",
            {
                "term_id": term["id"],
                "name": "HTTPS验收方案",
                "scope": {"type": "grade", "grades": ["高一"]},
                "profile": "balanced",
            },
        )
        key = uuid4().hex
        schedule_path = f"/api/v1/schedule-jobs?plan_id={plan['id']}"
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": key}
        response = client.post(schedule_path, headers=headers)
        assert response.status_code == 200, response.text
        job = poll(f"/api/v1/schedule-jobs/{response.json()['id']}")
        assert job["feasible"], job
        assert client.post(schedule_path, headers=headers).json()["id"] == job["id"]
        version = request("GET", f"/api/v1/schedule-versions/{job['result_version_id']}").json()
        assert len(version["entries"]) == 5
        checks["celery_schedule"] = {"id": job["id"], "entries": 5, "duplicate_idempotent": True}
        left, right = version["entries"][:2]
        positions = {item["id"]: (item["day"], item["period_id"]) for item in (left, right)}
        edited = post(
            f"/api/v1/schedule-versions/{version['id']}/commands",
            {
                "command_type": "SwapSessions",
                "expected_revision": version["revision"],
                "payload": {"entry_id": left["id"], "swap_entry_id": right["id"]},
                "idempotency_key": uuid4().hex,
            },
        )
        after = {e["id"]: (e["day"], e["period_id"]) for e in edited["entries"]}
        assert after[left["id"]] == positions[right["id"]]
        assert after[right["id"]] == positions[left["id"]]
        validation = post(f"/api/v1/schedule-versions/{version['id']}/validate", {})
        assert validation["valid"], validation
        published = post(
            f"/api/v1/schedule-versions/{version['id']}/publish",
            {
                "name": "HTTPS验收正式课表",
                "effective_from": "2026-09-01",
                "effective_to": "2027-01-31",
                "expected_revision": edited["revision"],
            },
        )
        assert published["state"] == "published"
        checks["swap_validate_publish"] = True
        report.update(term_id=term["id"], plan_id=plan["id"], version_id=version["id"])
        for extension in ("xlsx", "pdf"):
            export = post(
                "/api/v1/exports",
                {
                    "version_id": version["id"],
                    "format": extension,
                    "scope": {"type": "all"},
                },
            )
            poll(f"/api/v1/exports/{export['id']}")
            content = request("GET", f"/api/v1/exports/{export['id']}/download").content
            if extension == "xlsx":
                workbook = load_workbook(BytesIO(content), read_only=True)
                rows = list(workbook.active.values)
                assert len(rows) == 6, rows
                assert all(row[2] == "验收课程" and row[4] == "验收教师" for row in rows[1:])
                workbook.close()
            else:
                reader = PdfReader(BytesIO(content))
                text = "\n".join(page.extract_text() for page in reader.pages)
                assert len(reader.pages) >= 1 and text.count("验收课程") == 5, text
            (args.output / f"timetable.{extension}").write_bytes(content)
            checks[f"export_{extension}"] = {
                "id": export["id"],
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "content_validated": True,
            }
    (args.output / "https-acceptance.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    print("HTTPS import/schedule/swap/publish/export acceptance passed")


if __name__ == "__main__":
    main()
