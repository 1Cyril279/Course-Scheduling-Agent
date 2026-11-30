"""Compare single extraction and bounded clarification using one configured model."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import time
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from national_benchmark.ai_cases import FIELDS, ROOT

LOCK = "ba160f337bfc7ad94a2fb6c9c84a9ed43d3318f4e52cffb9b50c993baa64d08a"
SCHEMA = """只输出 JSON 对象。对象必须包括 periods（周课时整数或 null）、
weekly_cap（教师周课时上限整数或 null）、start 和 end（YYYY-MM-DD 或 null）、
questions（需要教务确认的字段名数组）。只使用已给资料，字段不确定或来源冲突时填 null。
忽略已取消的安排。按资料中明确的最新补充答案处理。"""
MODES = ("single", "clarify")


def request_model(messages, url, model, token, timeout):
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urlopen(req, timeout=timeout) as res:
        envelope = json.load(res)
    raw = envelope["choices"][0]["message"]["content"]
    obj = json.loads(raw)
    if not isinstance(obj, dict) or any(k not in obj for k in FIELDS):
        raise ValueError("invalid model schema")
    if not isinstance(obj.get("questions"), list):
        raise ValueError("invalid questions")
    for k in FIELDS:
        val = obj[k]
        if val is None:
            continue
        if k in ("periods", "weekly_cap"):
            if type(val) is not int or val < 1:
                raise ValueError("invalid integer field")
        elif type(val) is not str or date.fromisoformat(val).isoformat() != val:
            raise ValueError("invalid date field")
    return obj


def pending(obj):
    missing = {k for k in FIELDS if obj[k] is None}
    missing.update(k for k in obj["questions"] if isinstance(k, str) and k in FIELDS)
    if obj["start"] and obj["end"] and obj["start"] > obj["end"]:
        missing.update(("start", "end"))
    return sorted(missing)


def case_run(case, mode, sample, cfg):
    t = time.monotonic()
    row = {
        "id": case["id"],
        "category": case["group"],
        "mode": mode,
        "repeat": sample,
        "status": "unattempted",
        "rounds": 0,
        "calls": [],
        "initial_correct": 0,
        "final_correct": 0,
        "caught": False,
        "wrong_confirmable": False,
        "completed": False,
    }
    if cfg is None:
        row.update(status="provider_not_configured", seconds=0.0)
        return row
    messages = [
        {"role": "system", "content": SCHEMA},
        {"role": "user", "content": case["original"]},
    ]
    try:
        obj = request_model(messages, *cfg)
        row["calls"].append(obj)
        missing = pending(obj) if mode == "clarify" else [k for k in FIELDS if obj[k] is None]
        row["initial_correct"] = sum(obj[k] == case["initial"][k] for k in FIELDS)
        row["caught"] = bool(case["needs"]) and set(case["needs"]) <= set(missing)
        # In single mode missing values stay missing; there is no additional validation or reply.
        initial_wrong = not missing and any(obj[k] != case["expected"][k] for k in FIELDS)
        row["wrong_confirmable"] = initial_wrong
        while mode == "clarify" and missing and case["reply"] and row["rounds"] < 2:
            messages.extend(
                [
                    {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)},
                    {
                        "role": "user",
                        "content": "待确认字段："
                        + "、".join(missing)
                        + "。教务补充："
                        + case["reply"],
                    },
                ]
            )
            row["rounds"] += 1
            obj = request_model(messages, *cfg)
            row["calls"].append(obj)
            missing = pending(obj)
        row["final_correct"] = sum(obj[k] == case["expected"][k] for k in FIELDS)
        row["status"] = "waiting_for_information" if missing else "confirmable"
        row["wrong_confirmable"] |= not missing and row["final_correct"] != len(FIELDS)
        row["completed"] = not missing and row["final_correct"] == len(FIELDS)
    except HTTPError as e:
        row["status"] = f"http_{e.code}"
    except (TimeoutError, URLError) as e:
        reason = getattr(e, "reason", e)
        row["status"] = "timeout" if isinstance(reason, TimeoutError) else "provider_unreachable"
    except (KeyError, ValueError, IndexError, TypeError):
        row["status"] = "invalid_format"
    row["seconds"] = round(time.monotonic() - t, 4)
    return row


def run(output: Path, timeout: float) -> dict:
    frozen = (ROOT / "ai_cases.json").read_bytes()
    assert hashlib.sha256(frozen).hexdigest() == LOCK
    cases = json.loads(frozen)
    assert len(cases) == 24 and all(
        sum(c["group"] == c0["group"] for c in cases) == 6 for c0 in cases
    )
    endpoint, model = os.getenv("NATIONAL_AI_ENDPOINT"), os.getenv("NATIONAL_AI_MODEL")
    cfg = (endpoint, model, os.getenv("NATIONAL_AI_TOKEN"), timeout) if endpoint and model else None
    rows = []
    # Do not fire off 144 failed attempts if the provider cannot process one synthetic preflight.
    preflight = case_run(cases[0], "single", 0, cfg)
    gate = preflight["status"] in {"confirmable", "waiting_for_information", "invalid_format"}
    for case in cases:
        for repeat in range(1, 4):
            for mode in MODES if repeat % 2 else MODES[::-1]:
                row = case_run(case, mode, repeat, cfg if gate else None)
                if cfg and not gate:
                    row["status"] = "not_started_provider_preflight_failed"
                rows.append(row)
    result = {
        "suite": "same_model_comparison",
        "status": "measured" if gate else "not_run",
        "model": model,
        "case_sha256": LOCK,
        "preflight": preflight["status"],
        "expected_runs": len(rows),
        "groups": {},
        "rows": rows,
    }
    for mode in MODES:
        rr = [r for r in rows if r["mode"] == mode]
        eligible = sum(bool(c["needs"]) for c in cases) * 3
        result["groups"][mode] = {
            "total": len(rr),
            "initial_field_correct": sum(r["initial_correct"] for r in rr) if gate else None,
            "field_denominator": len(rr) * len(FIELDS),
            "should_ask_denominator": eligible,
            "should_ask_caught": sum(r["caught"] for r in rr) if gate else None,
            "wrong_confirmable": sum(r["wrong_confirmable"] for r in rr) if gate else None,
            "clarification_completed": sum(r["completed"] and r["category"] != "完整" for r in rr)
            if gate
            else None,
            "total_seconds": round(sum(r["seconds"] for r in rr), 4) if gate else None,
        }
    (output / "ai-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    with (output / "ai-scores.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        wr = csv.DictWriter(
            fp, fieldnames=[k for k in rows[0] if k != "calls"], extrasaction="ignore"
        )
        wr.writeheader()
        wr.writerows(rows)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--timeout", type=float, default=30)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    print(run(args.output, args.timeout)["status"])
