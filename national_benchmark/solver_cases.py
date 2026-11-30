"""Small controlled cases exercising the scheduler and production scope expansion."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from types import SimpleNamespace

from backend.modules.academic.domain import Slot
from backend.modules.scheduling.domain import ScheduledSession, SessionDemand
from backend.services.scheduling import expand_local_scope
from backend.solver.cp_sat import CpSatSolver
from backend.solver.ports import SolverInput
from backend.solver.validator import ScheduleValidator

SEEDS = (7, 19, 41)
SLOTS = tuple(Slot(day, f"p{period}", period) for day in range(3) for period in range(1, 6))
BASE = dict(
    zip(
        ("E1", "E2", "E3", "E4", "E5", "E6", "A1", "A2", "B1", "B2", "C1", "C2"),
        (0, 5, 1, 6, 3, 7, 10, 12, 13, 11, 10, 14),
        strict=True,
    )
)


def demand(
    key: str,
    req: str,
    occ: int,
    teacher: str,
    target: str,
    members: str,
    room: str,
    preferred: int,
    duration: int = 1,
) -> SessionDemand:
    return SessionDemand(
        key,
        req,
        occ,
        teacher,
        "teaching_class" if key.startswith("E") else "admin_class",
        target,
        frozenset(members.split()),
        room,
        None,
        duration,
        None,
        tuple(i for i in range(len(SLOTS)) if i % 5 <= 5 - duration),
        locked_slot_index=BASE[key] if key == "C2" else None,
        preferred_slot_index=preferred,
    )


def fixture() -> SolverInput:
    return SolverInput(
        SLOTS,
        (
            demand("E1", "化学走班", 0, "T1", "化学组", "A01 B01 C01", "专用教室", 0),
            demand("E2", "化学走班", 1, "T1", "化学组", "A01 B01 C01", "专用教室", 5),
            demand("E3", "生物走班", 0, "T2", "生物组", "A01 B02 C02", "专用教室", 1),
            demand("E4", "生物走班", 1, "T2", "生物组", "A01 B02 C02", "专用教室", 6),
            demand("E5", "地理走班", 0, "T3", "地理组", "A02 B02 C01", "专用教室", 2),
            demand("E6", "地理走班", 1, "T3", "地理组", "A02 B02 C01", "专用教室", 8),
            demand("A1", "一班数学", 0, "T4", "一班", "A01 A02", "一班教室", 10, 2),
            demand("A2", "一班语文", 0, "T5", "一班", "A01 A02", "一班教室", 12),
            demand("B1", "二班数学", 0, "T4", "二班", "B01 B02", "二班教室", 13),
            demand("B2", "二班语文", 0, "T5", "二班", "B01 B02", "二班教室", 11),
            demand("C1", "三班数学", 0, "T6", "三班", "C01 C02", "三班教室", 9),
            demand("C2", "三班语文", 0, "T5", "三班", "C01 C02", "三班教室", 14),
        ),
        (),
        time_limit_seconds=30,
        num_workers=1,
    )


def hard_conflicts(problem: SolverInput, sessions: list[ScheduledSession]) -> list[str]:
    return [
        issue.code
        for issue in ScheduleValidator().validate_solution(problem, sessions)
        if issue.level == "hard"
    ]


def walking() -> dict:
    problem = fixture()
    witness = [ScheduledSession(item, BASE[item.id]) for item in problem.demands]
    assert not hard_conflicts(problem, witness)
    positive = CpSatSolver().solve(problem)
    members = {d.id: sorted(d.student_ids) for d in problem.demands[:4]}
    twin = replace(
        problem,
        demands=tuple(
            replace(d, locked_slot_index=0) if d.id in {"E1", "E3"} else d for d in problem.demands
        ),
    )
    negative = CpSatSolver().solve(twin)
    twin_witness = [
        ScheduledSession(d, 0 if d.id in {"E1", "E3"} else BASE[d.id]) for d in twin.demands
    ]
    findings = hard_conflicts(twin, twin_witness)
    assert positive.complete and not hard_conflicts(problem, positive.sessions)
    assert negative.status == "infeasible" and findings
    return {
        "positive": positive.status,
        "expected_sessions": len(problem.demands),
        "positive_sessions": len(positive.sessions),
        "positive_hard": [],
        "negative": negative.status,
        "negative_validator": findings,
        "groups": members,
        "reference": BASE,
        "double_period": "A1",
    }


def cases() -> list[dict]:
    return [
        {"id": f"R{i + 1:02d}", "kind": kind, "target": target, "resource": resource}
        for i, (kind, target, resource) in enumerate(
            (
                ("教师禁排", "E1", "T1"),
                ("教师禁排", "E3", "T2"),
                ("教师禁排", "A2", "T5"),
                ("教室停用", "E1", "专用教室"),
                ("教室停用", "E3", "专用教室"),
                ("教室停用", "B1", "二班教室"),
                ("固定时段", "E1", None),
                ("固定时段", "E3", None),
                ("固定时段", "E5", None),
            )
        )
    ]


def comparison() -> list[dict]:
    problem = fixture()
    entries = [
        SimpleNamespace(
            id=d.id,
            requirement_id=d.requirement_id,
            occurrence=d.occurrence,
            walking_group_id=d.walking_group_id,
        )
        for d in problem.demands
    ]
    digest = hashlib.sha256(json.dumps(BASE, sort_keys=True).encode()).hexdigest()
    results = []
    for event in cases():
        chosen = event["target"]
        blocked = BASE[chosen]
        expanded, reasons = expand_local_scope(entries, [e for e in entries if e.id == chosen])
        scope = {e.id for e in expanded}
        changed_demands = []
        for d in problem.demands:
            applies = (event["kind"] == "教师禁排" and d.teacher_id == event["resource"]) or (
                event["kind"] == "教室停用" and d.room_id == event["resource"]
            )
            allowed = tuple(
                i
                for i in d.allowed_slot_indexes
                if not (applies and i <= blocked < i + d.duration and i // 5 == blocked // 5)
            )
            lock = (
                blocked + 1
                if event["kind"] == "固定时段" and d.id == chosen
                else d.locked_slot_index
            )
            changed_demands.append(replace(d, allowed_slot_indexes=allowed, locked_slot_index=lock))
        for seed in SEEDS:
            for mode in ("full", "local"):
                demands = tuple(
                    replace(d, locked_slot_index=BASE[d.id])
                    if mode == "local" and d.id not in scope
                    else d
                    for d in changed_demands
                )
                job = replace(problem, demands=demands, random_seed=seed)
                begin = time.monotonic()
                solved = CpSatSolver().solve(job)
                elapsed = time.monotonic() - begin
                schedule = {s.demand.id: s.slot_index for s in solved.sessions}
                hard = hard_conflicts(job, solved.sessions) if solved.complete else None
                changed = (
                    [d.id for d in demands if schedule.get(d.id) != BASE[d.id]]
                    if solved.complete
                    else []
                )
                valid = solved.complete and not hard and len(schedule) == len(demands)
                protected = [
                    d.id for d in demands if d.locked_slot_index == BASE[d.id] and d.id in changed
                ]
                if valid:
                    assert not protected
                results.append(
                    {
                        **event,
                        "seed": seed,
                        "base_sha256": digest,
                        "mode": mode,
                        "scope": sorted(scope),
                        "scope_reasons": reasons,
                        "status": solved.status,
                        "complete_valid": valid,
                        "changed_ids": changed,
                        "changed": len(changed) if valid else None,
                        "affected_students": len(
                            set().union(*(d.student_ids for d in demands if d.id in changed))
                        )
                        if valid
                        else None,
                        "soft_cost": sum(
                            schedule[d.id] != d.preferred_slot_index
                            for d in demands
                            if d.preferred_slot_index is not None
                        )
                        if valid
                        else None,
                        "protected_changes": protected,
                        "hard": hard,
                        "seconds": round(elapsed, 6),
                        "schedule": schedule,
                    }
                )
    return results
