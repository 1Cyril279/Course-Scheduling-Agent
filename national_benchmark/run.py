"""Run the reproducible scheduling suites and retain an outcome for each suite."""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import ortools

from national_benchmark import ai_compare, solver_cases


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_suite(name: str, root: Path) -> dict[str, Any]:
    if name == "replan":
        rows = solver_cases.comparison()
        fields = (
            "id",
            "kind",
            "seed",
            "mode",
            "status",
            "complete_valid",
            "changed",
            "affected_students",
            "soft_cost",
            "seconds",
        )
        with (root / "replan.csv").open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        write_json(root / "replan.json", rows)
        return {"outputs": ["replan.csv", "replan.json"]}
    if name == "walking":
        write_json(root / "walking.json", solver_cases.walking())
        return {"outputs": ["walking.json"]}
    if name == "ai":
        result = ai_compare.run(root, 30)
        return {
            "status": "passed" if result["status"] == "measured" else "skipped",
            "reason": result["preflight"],
            "outputs": ["ai-results.json", "ai-scores.csv"],
        }
    if name == "full-school-app":
        from national_benchmark.full_school_app import run

        run(root)
        return {"outputs": ["acceptance.json", "REPORT.md"]}
    env = {**os.environ, "SCHEDULER_ACCEPTANCE_OUTPUT_ROOT": str(root / "full-school")}
    with (root / "full-school.log").open("w", encoding="utf-8") as log:
        code = subprocess.run(
            [sys.executable, "-m", "scripts.verify_full_school"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        ).returncode
    return {
        "status": "passed" if code == 0 else "failed",
        "reason": f"exit code {code}",
        "outputs": ["full-school.log", "full-school/acceptance.json"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "suite",
        choices=(
            "small",
            "replan",
            "walking",
            "ai",
            "full-school",
            "full-school-app",
            "all",
        ),
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("--with-ai", action="store_true")
    args = parser.parse_args()
    if args.with_ai and args.suite != "all":
        parser.error("--with-ai is only valid with all")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    selected = {
        "small": ("replan", "walking"),
        "all": ("replan", "walking", "full-school", "ai"),
    }.get(args.suite, (args.suite,))
    results: dict[str, Any] = {}
    report = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "ortools": ortools.__version__,
        "seeds": solver_cases.SEEDS,
        "suites": results,
    }
    for name in selected:
        start = time.monotonic()
        if name == "ai" and args.suite == "all" and not args.with_ai:
            outcome = {"status": "skipped", "reason": "explicit AI opt-in required", "outputs": []}
        else:
            try:
                outcome = {"status": "passed", "reason": None, **run_suite(name, root)}
                if name == "ai" and outcome["status"] == "skipped":
                    outcome["status"] = "failed"
            except Exception as exc:
                outcome = {
                    "status": "failed",
                    "reason": type(exc).__name__,
                    "outputs": [
                        file
                        for file in ("acceptance.json", "REPORT.md")
                        if name == "full-school-app" and (root / file).is_file()
                    ],
                }
                print(f"{name}: {exc}", file=sys.stderr)
        results[name] = {**outcome, "seconds": round(time.monotonic() - start, 3)}
        write_json(root / "results.json", report)
    print(root / "results.json")
    if any(row["status"] == "failed" for row in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
