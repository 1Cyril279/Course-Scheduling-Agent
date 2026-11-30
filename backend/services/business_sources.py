"""Extract tabular business facts and keep conflicting file claims reviewable."""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any

from openpyxl import load_workbook

from backend.modules.ai_intake.semantic import SUBJECT_ALIASES

SUBJECT_NAMES = {code: name for code, name in SUBJECT_ALIASES.values()}


def workbook_facts(content: bytes, filename: str) -> dict[str, Any]:
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    result: dict[str, Any] = {
        "courses": [],
        "scopes": [],
        "rooms": [],
        "class_counts": [],
        "constraints": [],
        "multiple_sheets": len(workbook.worksheets) > 1,
    }
    try:
        for sheet in workbook.worksheets:
            values = sheet.iter_rows(values_only=True)
            headers = [str(value or "") for value in next(values, ())]
            for index, values_row in enumerate(values, start=2):
                row = dict(zip(headers, values_row, strict=False))
                source = f"{filename} 工作表 {sheet.title} 第 {index} 行"
                if {"subject_code", "target_name", "weekly_lessons"} <= set(headers):
                    result["courses"].append(
                        {
                            "class_name": str(row["target_name"]),
                            "subject_name": SUBJECT_NAMES.get(
                                str(row["subject_code"]), str(row["subject_code"])
                            ),
                            "weekly_lessons": row["weekly_lessons"],
                            "source_ref": source,
                        }
                    )
                if {"班级范围", "生效开始", "生效结束"} <= set(headers):
                    result["scopes"].append(
                        {
                            "class_name": str(row.get("班级范围") or ""),
                            "effective_from": row.get("生效开始"),
                            "effective_to": row.get("生效结束"),
                            "source_ref": source,
                        }
                    )
                if {"name", "capacity", "room_type"} <= set(headers):
                    result["rooms"].append(
                        {
                            "name": str(row["name"]),
                            "capacity": row["capacity"],
                            "source_ref": source,
                        }
                    )
                if {"name", "grade", "student_count"} <= set(headers):
                    result["class_counts"].append(
                        {"class_name": str(row["name"]), "source_ref": source}
                    )
                if {"行政班", "科目代码"} <= set(headers):
                    result["constraints"].append(
                        {
                            "class_name": str(row["行政班"]),
                            "subject_name": SUBJECT_NAMES.get(
                                str(row["科目代码"]), str(row["科目代码"])
                            ),
                            "source_ref": source,
                        }
                    )
    finally:
        workbook.close()
    return result


def source_findings(draft: dict[str, Any], latest: str) -> list[dict[str, Any]]:
    """File proposals never silently override canonical table claims.

    Only an explicit subsequent user answer resolves a conflict. File text is
    evidence, so even an imperative 'adjust to' inside a document is not consent.
    """
    facts = draft.get("_business_sources") or {}
    findings = []
    locations = draft.get("_source_locations") or []
    resolutions = dict(draft.get("_source_resolutions") or {})
    for scope in facts.get("scopes", []):
        key = scope["source_ref"]
        if re.search(r"高[一二三123].{0,8}班", latest) and re.search(
            r"本学期全部|整个学期|\d{4}-\d{2}-\d{2}", latest
        ):
            resolutions[key] = True
        ambiguous = not re.search(r"高[一二三123]", scope["class_name"])
        missing_dates = not scope.get("effective_from") or not scope.get("effective_to")
        if (ambiguous or missing_dates) and not resolutions.get(key):
            findings.append(
                {
                    "code": "source.scope_ambiguous",
                    "level": "blocking",
                    "title": "申请范围或日期不明确",
                    "detail": (
                        f"申请写为“{scope['class_name']}”，请确认哪个年级、哪些班、何时生效；"
                        "日期可明确采用本学期全部。"
                    ),
                    "sources": [{"source_ref": key}],
                    "related_entities": [
                        {"type": "schedule_scope", "id": key, "label": scope["class_name"]}
                    ],
                }
            )
    for fact in facts.get("courses", []):
        class_name, subject = fact["class_name"], fact["subject_name"]
        key = f"{class_name}/{subject}"
        if isinstance(resolutions.get(key), dict):
            choice = resolutions[key]["weekly_lessons"]
            _set_weekly(draft, class_name, subject, choice)
            continue
        for source in locations:
            if "工作表" in source["source_ref"]:
                continue
            pattern = (
                rf"{re.escape(class_name)}\s*{re.escape(subject)}"
                r"[^。\n]{0,35}?(?:每周|周课时)[^\d]{0,5}(\d+)\s*节"
            )
            match = re.search(pattern, str(source.get("raw_text") or ""))
            if not match or int(match[1]) == fact["weekly_lessons"]:
                continue
            answer_values = re.findall(r"(\d+)\s*节", latest)
            if re.search(r"采用|以.{0,20}为准|正式|确认|更正|保持", latest) and any(
                value in {str(fact["weekly_lessons"]), match[1]} for value in answer_values
            ):
                choice = next(
                    int(value)
                    for value in reversed(answer_values)
                    if value in {str(fact["weekly_lessons"]), match[1]}
                )
                resolutions[key] = {"answer": latest, "weekly_lessons": choice}
                _set_weekly(draft, class_name, subject, choice)
                break
            findings.append(
                {
                    "code": "source.weekly_lessons_conflict",
                    "level": "blocking",
                    "title": "周课时来源矛盾",
                    "detail": (
                        f"{class_name}{subject}表格为每周{fact['weekly_lessons']}节，"
                        f"业务说明为{match[1]}节。采用哪个口径，是否已正式调整？"
                    ),
                    "sources": [
                        {"source_ref": fact["source_ref"]},
                        {"source_ref": source["source_ref"]},
                    ],
                    "related_entities": [
                        {"type": "course_requirement", "id": key, "label": class_name + subject}
                    ],
                }
            )
            break
    draft["_source_resolutions"] = resolutions
    return findings


def _set_weekly(draft: dict[str, Any], class_name: str, subject: str, choice: int) -> None:
    for row in draft.get("course_patterns", []):
        if class_name in row.get("class_names", []) and row.get("subject_name") == subject:
            row["weekly_lessons"] = choice
            return
    draft.setdefault("course_patterns", []).append(
        {
            "grade": class_name[:2],
            "class_names": [class_name],
            "subject_name": subject,
            "weekly_lessons": choice,
            "duration": 1,
        }
    )
