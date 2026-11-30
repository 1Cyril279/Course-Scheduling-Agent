"""Acceptance of the application path against the synthetic full-school data."""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from scripts.verify_full_school import TEST_END, TEST_START, source_hashes

EXPECTED = {
    "admin_classes": 39,
    "students": 1761,
    "teachers": 112,
    "teaching_classes": 135,
    "course_requirements": 460,
    "rooms": 76,
}
HEADERS = ("星期", "节次", "课程", "班级/教学班", "教师", "教室", "走班组")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


class Application:
    def __init__(self, client: httpx.Client, deadline: float) -> None:
        self.client = client
        self.deadline = deadline

    def request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        key: str | None = None,
        statuses: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "全校应用验收超过 45 分钟")
        csrf = self.client.cookies.get("scheduler_csrf")
        headers = {"X-CSRF-Token": csrf} if csrf else {}
        if key:
            headers["Idempotency-Key"] = key
        response = self.client.request(
            method,
            path,
            json=payload,
            headers=headers,
            timeout=min(remaining, 30),
        )
        require(response.status_code in statuses, f"{method} {path}: HTTP {response.status_code}")
        return response

    def terminal(self, path: str) -> dict[str, Any]:
        while True:
            current: dict[str, Any] = self.request("GET", path).json()
            if current["status"] in {"completed", "failed", "cancelled"}:
                return current
            time.sleep(1)


def verify_exports(
    app: Application,
    version_id: str,
    scope: dict[str, Any],
    expected: list[tuple[str, ...]],
    other_teacher: str = "",
) -> dict[str, Any]:
    summary = {}
    for fmt in ("xlsx", "pdf"):
        job = app.request(
            "POST",
            "/exports",
            {
                "version_id": version_id,
                "format": fmt,
                "scope": scope,
            },
            key=uuid.uuid4().hex,
        ).json()
        path = f"/exports/{job['id']}"
        require(app.terminal(path)["status"] == "completed", f"{fmt} 导出失败")
        response = app.request("GET", path + "/download")
        content = response.content
        digest = hashlib.sha256(content).hexdigest()
        if fmt == "xlsx":
            require("spreadsheetml" in response.headers["content-type"], "XLSX 类型错误")
            book = load_workbook(io.BytesIO(content), read_only=True)
            try:
                rows = iter(book.active.values)
                require(tuple(next(rows)) == HEADERS, "XLSX 表头错误")
                normalized = [tuple(str(cell or "") for cell in row) for row in rows]
            finally:
                book.close()
            courses = [row for row in normalized if row[-1] != "固定活动"]
            require(Counter(courses) == Counter(expected), "XLSX 与持久化课次不一致")
            summary[fmt] = {
                "sha256": digest,
                "course_rows": len(courses),
                "activity_rows": len(normalized) - len(courses),
            }
        else:
            require("application/pdf" in response.headers["content-type"], "PDF 类型错误")
            pages = PdfReader(io.BytesIO(content)).pages
            text = "".join("".join((page.extract_text() or "").split()) for page in pages)
            require(bool(pages) and all(header in text for header in HEADERS), "PDF 表头错误")
            for row in (expected[0], expected[len(expected) // 2], expected[-1]):
                require("".join("".join(row).split()) in text, "PDF 课次抽查失败")
            require(not other_teacher or other_teacher not in text, "教师 PDF 包含其他教师")
            summary[fmt] = {"sha256": digest, "pages": len(pages), "samples_checked": 3}
    return summary


def run(root: Path) -> None:
    from dataclasses import replace

    from backend.api.security import hash_password
    from backend.infrastructure.models import (
        AccountRole,
        AdminClass,
        CourseRequirement,
        JobEvent,
        Period,
        Room,
        ScheduleEntry,
        ScheduleSnapshot,
        ScheduleVersion,
        School,
        Subject,
        Teacher,
        TeachingClass,
        Term,
        User,
    )
    from backend.modules.scheduling.domain import ScheduledSession
    from backend.services.scheduling import _solver_input
    from backend.solver.validator import ScheduleValidator

    deadline = time.monotonic() + 45 * 60
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    from scripts.build_release import include

    dirty = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=False,
    )
    source_clean = dirty.returncode == 0 and not any(
        include(Path(item[3:])) for item in dirty.stdout.split("\0") if len(item) > 3
    )
    report: dict[str, Any] = {
        "status": "running",
        "commit": commit.stdout.strip() if commit.returncode == 0 else None,
        "source_clean": source_clean,
        "environment": "synthetic SQLite, local application background tasks",
        "steps": {},
        "source_hashes_before": source_hashes(),
    }

    def save() -> None:
        (root / "acceptance.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        steps = "\n".join(f"- {name}: {status}" for name, status in report["steps"].items())
        schedule = report.get("schedule")
        details = ""
        if schedule:
            details = (
                f"\n已持久化 {schedule['scheduled']} 节，独立校验硬冲突 "
                f"{schedule['hard_conflicts']}。求解状态 `{schedule['solver_status']}`，"
                f"任务耗时 {schedule['seconds']} 秒。\n"
            )
        if report.get("exports"):
            details += "\n管理员全校及教师本人 XLSX、PDF 文件内容核对通过。\n"
        if report.get("failure"):
            details += f"\n失败原因：{report['failure']}\n"

        (root / "REPORT.md").write_text(
            f"# 全校应用闭环验收\n\n状态：{report['status']}\n\n"
            f"环境：模拟资料、隔离 SQLite、本地应用后台任务。\n\n{steps}\n{details}",
            encoding="utf-8",
        )

    save()
    phase = "import"
    try:
        with tempfile.TemporaryDirectory(prefix="scheduler-app-") as state:
            state_root = Path(state)
            imports = state_root / "imports"
            env = {
                **os.environ,
                "APP_ENV": "test",
                "SEED_DEMO": "false",
                "USE_CELERY": "false",
                "COOKIE_SECURE": "false",
                "LOCAL_WORKER_ENABLED": "false",
                "OBJECT_STORAGE_DRIVER": "local",
                "LOCAL_STORAGE_ROOT": str(state_root / "store"),
                "SCHEDULER_ACCEPTANCE_OUTPUT_ROOT": str(imports),
                "TMPDIR": state,
                "TEMP": state,
                "TMP": state,
            }
            with (state_root / "import.log").open("wb") as log:
                subprocess.run(
                    [sys.executable, "-m", "scripts.verify_full_school", "--imports-only"],
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=max(1, deadline - time.monotonic()),
                )
            imported = json.loads((imports / "import-fidelity/acceptance.json").read_text())
            counts = imported["database_counts"]
            require(
                all(counts.get(key) == value for key, value in EXPECTED.items()), "导入计数不符"
            )
            require(imported["import_fidelity"]["valid"], "导入字段保真检查失败")
            require(imported["source_hashes_unchanged"], "导入修改了源文件")
            report["database_counts"] = counts
            report["steps"][phase] = "passed"
            save()

            phase = "startup"
            db_path = Path(imported["isolated_database"]).resolve()
            require(db_path.is_relative_to(state_root.resolve()), "数据库不在隔离目录")
            env["DATABASE_URL"] = f"sqlite:///{db_path}"
            engine = create_engine(env["DATABASE_URL"])
            password = secrets.token_urlsafe(24)
            with Session(engine) as db:
                actor = db.scalar(select(User).where(User.username == "acceptance-admin"))
                term = db.scalar(select(Term))
                school = db.scalar(select(School))
                assert actor is not None and term is not None and school is not None
                actor.password_hash = hash_password(password)
                term_id, school_id = term.id, school.id
                db.commit()
            with socket.socket() as reserved, (state_root / "server.log").open("wb") as log:
                reserved.bind(("127.0.0.1", 0))
                reserved.listen()
                port = reserved.getsockname()[1]
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "apps.api.main:app",
                        "--fd",
                        str(reserved.fileno()),
                        "--no-access-log",
                    ],
                    env=env,
                    pass_fds=(reserved.fileno(),),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                try:
                    base = f"http://127.0.0.1:{port}/api/v1/"
                    with (
                        httpx.Client(base_url=base, trust_env=False) as admin_client,
                        httpx.Client(base_url=base, trust_env=False) as teacher_client,
                    ):
                        for _ in range(100):
                            require(proc.poll() is None, "应用服务启动失败")
                            try:
                                if admin_client.get(
                                    f"http://127.0.0.1:{port}/api/health", timeout=0.5
                                ).is_success:
                                    break
                            except httpx.TransportError:
                                pass
                            time.sleep(0.1)
                        else:
                            raise RuntimeError("应用服务未就绪")
                        admin = Application(admin_client, deadline)
                        teacher = Application(teacher_client, deadline)
                        admin.request(
                            "POST",
                            "/auth/login",
                            {
                                "username": "acceptance-admin",
                                "password": password,
                            },
                        )
                        phase = "schedule"
                        dates = {
                            "effective_from": TEST_START.isoformat(),
                            "effective_to": TEST_END.isoformat(),
                        }
                        plan = admin.request(
                            "POST",
                            "/schedule-plans",
                            {
                                "term_id": term_id,
                                "name": "全校应用验收",
                                "scope": {"type": "all"},
                                **dates,
                            },
                        ).json()
                        began = time.monotonic()
                        task = admin.request(
                            "POST", f"/schedule-jobs?plan_id={plan['id']}", key=uuid.uuid4().hex
                        ).json()
                        task = admin.terminal(f"/schedule-jobs/{task['id']}")
                        require(
                            task["status"] == "completed"
                            and task["feasible"]
                            and bool(task["result_version_id"]),
                            f"全校任务未完成：{task['status']} {task['stage']}",
                        )
                        version_id = task["result_version_id"]
                        route = f"/schedule-versions/{version_id}"
                        draft = admin.request("GET", route).json()

                        with Session(engine) as db:
                            version = db.get(ScheduleVersion, version_id)
                            snapshot = db.get(ScheduleSnapshot, task["snapshot_id"])
                            assert version is not None and snapshot is not None
                            problem = _solver_input(snapshot)
                            entries = list(
                                db.scalars(
                                    select(ScheduleEntry).where(
                                        ScheduleEntry.version_id == version_id,
                                    )
                                )
                            )
                            expected_demands = {
                                (d.requirement_id, d.occurrence): d for d in problem.demands
                            }
                            keys = [(entry.requirement_id, entry.occurrence) for entry in entries]
                            require(
                                len(keys) == len(draft["entries"]) == len(set(keys)) == 1680
                                and set(keys) == set(expected_demands),
                                "持久化课次不完整",
                            )
                            slot_ids = {
                                (s.day, s.period_id): i for i, s in enumerate(problem.slots)
                            }
                            sessions = [
                                ScheduledSession(
                                    replace(
                                        expected_demands[(e.requirement_id, e.occurrence)],
                                        teacher_id=e.teacher_id,
                                        room_id=e.room_id,
                                        duration=e.duration,
                                    ),
                                    slot_ids[(e.day, e.period_id)],
                                )
                                for e in entries
                            ]
                            findings = ScheduleValidator().validate_solution(problem, sessions)
                            require(
                                not any(f.level == "hard" for f in findings), "独立校验存在硬冲突"
                            )
                            completed = db.scalar(
                                select(JobEvent).where(
                                    JobEvent.job_id == task["id"],
                                    JobEvent.event_type == "job.completed",
                                )
                            )
                            assert completed is not None
                            report["schedule"] = {
                                "scheduled": len(keys),
                                "hard_conflicts": 0,
                                "version_id": version_id,
                                "solver_status": completed.payload["solver_status"],
                                "seconds": round(time.monotonic() - began, 3),
                            }

                            # Compare exports against the persisted assignments.
                            days = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
                            teacher_names = {t.id: t.name for t in db.scalars(select(Teacher))}
                            targets = {c.id: c.name for c in db.scalars(select(AdminClass))}
                            targets.update(
                                {c.id: c.name for c in db.scalars(select(TeachingClass))}
                            )
                            periods = {p.id: p.name for p in db.scalars(select(Period))}
                            rooms = {r.id: r.name for r in db.scalars(select(Room))}
                            subjects = dict(
                                db.execute(
                                    select(CourseRequirement.id, Subject.name).join(Subject)
                                ).all()
                            )
                            rows = [
                                (
                                    e.teacher_id,
                                    (
                                        days[e.day],
                                        periods[e.period_id],
                                        subjects[e.requirement_id],
                                        targets[e.target_id],
                                        teacher_names[e.teacher_id],
                                        rooms.get(e.room_id or "", ""),
                                        e.walking_group_id or "",
                                    ),
                                )
                                for e in entries
                            ]
                            teacher_id = min(e.teacher_id for e in entries)
                            own_keys = {
                                (e.requirement_id, e.occurrence)
                                for e in entries
                                if e.teacher_id == teacher_id
                            }
                            other_id = next(key for key in teacher_names if key != teacher_id)
                            own_permissions = {"schedule.view.own", "report.export.own"}
                            own_role = AccountRole(
                                school_id=school_id,
                                name="验收教师本人课表权限",
                                base_role="teacher",
                                permissions=sorted(own_permissions),
                            )
                            db.add(own_role)
                            db.flush()
                            db.add(
                                User(
                                    school_id=school_id,
                                    username="acceptance-teacher",
                                    display_name="隔离验收教师",
                                    password_hash=hash_password(password),
                                    role="teacher",
                                    role_id=own_role.id,
                                    teacher_id=teacher_id,
                                    grade_scope=[],
                                )
                            )
                            db.commit()

                        report["steps"][phase] = "passed"
                        save()
                        phase = "publish"
                        teacher_session = teacher.request(
                            "POST",
                            "/auth/login",
                            {
                                "username": "acceptance-teacher",
                                "password": password,
                            },
                        ).json()
                        require(
                            set(teacher_session["permissions"]) == own_permissions,
                            "教师验收账号未绑定本人课表权限",
                        )
                        teacher.request("GET", route, statuses=(403, 404))
                        publication = {
                            "name": "全校验收发布",
                            "expected_revision": draft["revision"],
                            **dates,
                        }
                        validation = draft["validation_report"]
                        if validation.get("soft_violations", 0):
                            denied = admin.request(
                                "POST",
                                route + "/publish",
                                publication,
                                key=uuid.uuid4().hex,
                                statuses=(409,),
                            )
                            require(
                                denied.json()["code"] == "schedule.strategy_required",
                                "发布未按软约束审阅规则拦截",
                            )
                            accepted = admin.request(
                                "POST",
                                route + "/strategy-decisions",
                                {
                                    "expected_revision": draft["revision"],
                                    "validation_digest": draft["strategy_review"][
                                        "validation_digest"
                                    ],
                                    "decision": "accept",
                                },
                                key=uuid.uuid4().hex,
                            ).json()
                            publication["expected_revision"] = accepted["revision"]
                        key = uuid.uuid4().hex
                        for _ in range(2):
                            published = admin.request(
                                "POST", route + "/publish", publication, key=key
                            ).json()
                            require(
                                published["id"] == version_id and published["state"] == "published",
                                "发布或幂等重放失败",
                            )
                        report["steps"][phase] = "passed"
                        save()
                        phase = "teacher_export"
                        visible = teacher.request("GET", route).json()["entries"]
                        require(
                            {(e["requirement_id"], e["occurrence"]) for e in visible} == own_keys
                            and all(e["teacher_id"] == teacher_id for e in visible),
                            "教师课表范围不符",
                        )
                        teacher.request(
                            "POST",
                            "/exports",
                            {
                                "version_id": version_id,
                                "format": "xlsx",
                                "scope": {"type": "teacher", "teacher_ids": [other_id]},
                            },
                            key=uuid.uuid4().hex,
                            statuses=(403,),
                        )
                        admin_exports = verify_exports(
                            admin, version_id, {"type": "all"}, [row for _, row in rows]
                        )
                        own_exports = verify_exports(
                            teacher,
                            version_id,
                            {"type": "teacher", "teacher_ids": [teacher_id]},
                            [row for owner, row in rows if owner == teacher_id],
                            teacher_names[other_id]
                            if teacher_names[other_id] != teacher_names[teacher_id]
                            else "",
                        )
                        report["teacher_scope"] = {
                            "permissions": sorted(own_permissions),
                            "visible_occurrences": len(visible),
                            "other_teacher_export_denied": True,
                            "draft_access_denied": True,
                        }
                        report["exports"] = {"admin": admin_exports, "teacher": own_exports}
                        report["steps"][phase] = "passed"
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    engine.dispose()
        report["source_hashes_after"] = source_hashes()
        phase = "source_hash"
        require(report["source_hashes_before"] == report["source_hashes_after"], "模拟资料哈希变化")
        report["steps"][phase] = "passed"
        report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["steps"][phase] = "failed"
        report["failure"] = str(exc)
        report["source_hashes_after"] = source_hashes()
        raise
    finally:
        save()
