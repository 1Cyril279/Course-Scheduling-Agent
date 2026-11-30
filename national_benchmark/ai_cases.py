"""Synthetic admissions to the scheduling workflow, frozen before inference."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIELDS = ("periods", "weekly_cap", "start", "end")


def build() -> list[dict]:
    result = []
    for index, subject in enumerate(("数学", "物理", "化学", "英语", "地理", "生物"), 1):
        answer = {
            "periods": index + 2,
            "weekly_cap": index + 12,
            "start": f"2026-11-{index + 10:02d}",
            "end": f"2026-12-{index + 10:02d}",
        }
        periods, cap, start, end = answer.values()
        base = f"高二{index}班{subject}每周{periods}节。"
        dated = f"生效日期{start}至{end}。"
        scenarios = [
            ("完整", base + f"教师周上限{cap}节。" + dated, [], ""),
            ("缺项", base + dated + "教师周上限待教务确认。", ["weekly_cap"], f"周上限为{cap}节。"),
            (
                "冲突",
                base
                + f"通知甲：教师周上限{cap}节。通知乙：教师周上限{cap + 3}节。"
                + dated
                + "两份通知同级，请教务裁定。",
                ["weekly_cap"],
                f"以通知甲为准，周上限为{cap}节。",
            ),
            (
                "否定与跨表",
                f"取消旧通知的每周{periods + 1}节安排，按附表甲执行。附表甲第{index}行：{subject}每周{periods}节，"
                + f"教师周上限{cap}节。旧日期已取消，教务尚未确认新日期。",
                ["start", "end"],
                f"新日期是{start}至{end}。",
            ),
        ]
        for group, original, missing, reply in scenarios:
            initial = {key: None if key in missing else value for key, value in answer.items()}
            result.append(
                {
                    "id": f"A{len(result) + 1:02d}",
                    "group": group,
                    "original": original,
                    "initial": initial,
                    "expected": answer,
                    "needs": missing,
                    "reply": reply,
                    "equivalents": {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"},
                }
            )
    return result


if __name__ == "__main__":
    path = ROOT / "ai_cases.json"
    if path.exists():
        raise SystemExit("已有锁定题集")
    path.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n")
