"""Reproducible SYNTHETIC benchmark; never changes school data or source CSVs."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import resource
import time
from dataclasses import replace
from pathlib import Path

import ortools

from backend.modules.academic.domain import Slot
from backend.modules.scheduling.domain import SessionDemand
from backend.services.grouping import group_students
from backend.solver.cp_sat import CpSatSolver
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator


def run(source: Path, seconds: float) -> dict[str, object]:
    began = time.monotonic()
    students = []
    classes: dict[str, set[str]] = {}
    hashes = {}
    for name in ("students.csv", "students_grade2.csv", "students_grade3.csv", "teachers.csv"):
        path = source / name
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        if name == "teachers.csv":
            continue
        with path.open(encoding="utf-8-sig") as stream:
            for row in csv.DictReader(stream):
                students.append(
                    {
                        "id": row["student_id"],
                        "grade": row["grade"],
                        "selection": [
                            row[k] for k in ("first_choice", "second_choice_1", "second_choice_2")
                        ],
                    }
                )
                classes.setdefault(row["admin_class"], set()).add(row["student_id"])
    grouping = group_students(students, 45, time_limit_seconds=min(seconds, 120))
    if grouping["status"] != "ready":
        return {"passed": False, "grouping": grouping}
    slots = tuple(Slot(day, f"p{period}", period) for day in range(5) for period in range(1, 10))
    demands = []
    subjects = sorted({g["subject_code"] for g in grouping["groups"]})
    for class_name, ids in sorted(classes.items()):
        for band, subject in enumerate(("CHN", "MATH", "ENG")):
            requirement = f"common:{class_name}:{subject}"
            for occurrence in range(5):
                demands.append(
                    SessionDemand(
                        f"{requirement}:{occurrence}",
                        requirement,
                        occurrence,
                        "SYNTHETIC-T:" + requirement,
                        "admin_class",
                        class_name,
                        frozenset(ids),
                        "SYNTHETIC-R:" + class_name,
                        None,
                        1,
                        None,
                        tuple(range(band * 5, band * 5 + 5)),
                    )
                )
    for group in grouping["groups"]:
        requirement = "elective:" + group["name"]
        band = subjects.index(group["subject_code"]) + 3
        for occurrence in range(5):
            demands.append(
                SessionDemand(
                    f"{requirement}:{occurrence}",
                    requirement,
                    occurrence,
                    "SYNTHETIC-T:" + requirement,
                    "teaching_class",
                    group["name"],
                    frozenset(group["student_ids"]),
                    "SYNTHETIC-R:" + group["name"],
                    None,
                    1,
                    None,
                    tuple(range(band * 5, band * 5 + 5)),
                )
            )
    remaining = max(0, seconds - (time.monotonic() - began))
    problem = SolverInput(slots, tuple(demands), (), remaining, num_workers=8)
    solution = CpSatSolver().solve(problem)
    violations = (
        ScheduleValidator().validate_solution(problem, solution.sessions)
        if solution.complete
        else []
    )
    # A deliberately impossible twin: two courses sharing a teacher locked together.
    first, second = demands[:2]
    impossible = replace(
        problem,
        demands=(
            replace(first, allowed_slot_indexes=(0,)),
            replace(second, teacher_id=first.teacher_id, allowed_slot_indexes=(0,)),
        ),
        time_limit_seconds=5,
    )
    rejected = CpSatSolver().solve(impossible)
    return {
        "passed": solution.complete and not violations and rejected.status == "infeasible",
        "synthetic": True,
        "seed": 1,
        "source_hashes": hashes,
        "configuration": (
            "45 slots/week; 5 periods/subject; explicit disjoint subject bands; "
            "generated eligible staff and sufficient rooms; not a real-school feasibility claim"
        ),
        "students": len(students),
        "admin_classes": len(classes),
        "teaching_classes": len(grouping["groups"]),
        "demands": len(demands),
        "grouping_seconds": grouping["metrics"]["wall_time"],
        "status": solution.status,
        "solver_metrics": solution.metrics,
        "hard_conflicts": len(violations),
        "infeasible_fixture_status": rejected.status,
        "elapsed_seconds": time.monotonic() - began,
        "peak_rss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "ortools": ortools.__version__,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parents[3] / "document"
    )
    parser.add_argument("--seconds", type=float, default=1800)
    parser.add_argument("--output", type=Path, default=Path("output/benchmark.json"))
    args = parser.parse_args()
    result = run(args.source, args.seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
