"""Conservative compatibility fixes at the model/business-contract boundary."""

from __future__ import annotations

import copy
import re
from typing import Any

from backend.modules.ai_intake.semantic import SUBJECT_ALIASES


def normalize_semantic(draft: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(draft)
    for field in ("schedule_definition", "grouping_policy", "course_priority_scheme"):
        if result.get(field) == {}:
            result[field] = None
    for course in result.get("course_patterns", []):
        preferences = course.get("time_preferences")
        if isinstance(preferences, dict):
            # Empty conceptual arrays contain no policy. Nonempty unknown keys
            # remain visible to validation, rather than losing user preferences.
            course["time_preferences"] = {
                k: v
                for k, v in preferences.items()
                if not (k in {"preferred_segments", "preferred_slots", "avoid_slots"} and v == [])
            }
    aliases = {
        "block_length": ("consecutive_length", "duration"),
        "block_occurrences_per_week": ("weekly_count", "block_weekly_count"),
        "single_occurrences_per_week": ("single_lesson_count", "single_lesson_weekly_count"),
    }
    for rule in result.get("rule_intents", []):
        if rule.get("rule_type") != "consecutive":
            continue
        params = rule.setdefault("parameters", {})
        for key, alternatives in aliases.items():
            values = [params[name] for name in (key, *alternatives) if name in params]
            if values and all(v == values[0] for v in values):
                params[key] = values[0]
                for name in alternatives:
                    params.pop(name, None)
            elif values:
                result.setdefault("unresolved", []).append(
                    {
                        "field": "rule_intents.parameters",
                        "reason": "连堂规则中同一参数有不同数值，请编辑规则确认。",
                        "raw_text": str(params),
                    }
                )
        if all(
            isinstance(params.get(k), int) and not isinstance(params.get(k), bool) for k in aliases
        ):
            refs = {
                (ref.get("class_name"), ref.get("subject_name"))
                for ref in rule.get("course_refs", [])
            }
            for course in result.get("course_patterns", []):
                if any(
                    (name, course.get("subject_name")) in refs
                    for name in course.get("class_names", [])
                ):
                    # The v2 rule owns the complete mixed session pattern.
                    # duration is only the fallback for courses without it.
                    course["duration"] = 1
    return result


def cover_explicit_weekly_facts(draft: dict[str, Any], source: str) -> dict[str, Any]:
    """Recover unambiguous stated totals; block unsupported/ambiguous totals.

    Only a named subject followed by an explicit weekly-total phrase qualifies.
    Teacher capacities, block occurrences and per-session duration are excluded.
    This supplements extraction, and never infers a total from an old schedule.
    """
    result = copy.deepcopy(draft)
    number = r"(?:\d{1,3}|[零一二两三四五六七八九十]{1,3})"
    names = "|".join(map(re.escape, sorted(SUBJECT_ALIASES, key=len, reverse=True)))
    expression = re.compile(
        rf"(?P<subject>{names})\s*(?:课程)?\s*(?:排课)?[\s，,:：]*"
        rf"(?:每周(?:总课时|总计|共)?|周总课时|周课时)\s*"
        rf"(?:由\s*{number}\s*节\s*(?:改为|改成|调整为))?"
        rf"(?:为|是|安排|排|改为|改成)?\s*(?P<count>{number})\s*节"
    )
    digits = {v: i for i, v in enumerate("零一二三四五六七八九")}
    digits["两"] = 2

    def integer(text: str) -> int:
        if text.isdigit():
            return int(text)
        if "十" in text:
            left, right = text.split("十")
            return digits.get(left, 1) * 10 + digits.get(right, 0)
        return digits.get(text, 0)

    # A class can have a nonnumeric name. Reuse a model-provided name only when
    # it literally occurs in the user's source; never guess scope from a row.
    named_classes = {
        str(name)
        for row in result.get("course_patterns", [])
        for name in row.get("class_names", [])
        if name
    } | {str(name) for name in (result.get("schedule_scope") or {}).get("class_names", []) if name}
    class_expression = r"(?:高[一二三123]|初[一二三123])\s*\d{1,2}\s*班"
    if named_classes:
        class_expression = "|".join(
            [
                *(re.escape(name) for name in sorted(named_classes, key=len, reverse=True)),
                class_expression,
            ]
        )
    classes = list(re.finditer(class_expression, source))
    matches = list(expression.finditer(source))
    for match in matches:
        subject = SUBJECT_ALIASES[match["subject"]][1]
        weekly = integer(match["count"])
        previous_classes = [c for c in classes if c.end() <= match.start()]
        local = previous_classes[-1] if previous_classes else None
        boundary = max(
            (m.end() for m in re.finditer(r"[。；;\n]", source[: match.start()])), default=0
        )
        local_names = {
            re.sub(r"\s+", "", c.group()) for c in previous_classes if c.start() >= boundary
        }
        ambiguous_scope = len(local_names) > 1
        # Repeated mentions of the same class are harmless; multiple class
        # scopes without a local mention require the operator to resolve them.
        class_name = re.sub(r"\s+", "", local.group()) if local else None
        if class_name is None:
            candidates = (result.get("schedule_scope") or {}).get("class_names", [])
            if len(candidates) == 1:
                class_name = candidates[0]
        if not class_name or weekly < 1 or ambiguous_scope:
            result.setdefault("unresolved", []).append(
                {
                    "field": "course_patterns.weekly_lessons",
                    "reason": (
                        f"已明确{subject}每周{match['count']}节，"
                        "但班级或有效课时未匹配，请在课程资料中确认。"
                    ),
                    "raw_text": match.group(),
                }
            )
            continue
        rows = result.setdefault("course_patterns", [])
        row = next(
            (
                r
                for r in rows
                if r.get("subject_name") == subject and r.get("class_names") == [class_name]
            ),
            None,
        )
        if row is None:
            row = {
                "grade": class_name[:2],
                "class_names": [class_name],
                "subject_name": subject,
                "teacher_name": None,
                "room_name": None,
                "duration": 1,
            }
            rows.append(row)
        row["weekly_lessons"] = weekly
        result.setdefault("evidence", []).append(
            {
                "source_ref": "用户原文：" + match.group(),
                "fact_ref": f"course_patterns.{class_name}.{subject}.weekly_lessons",
                "confidence": 1,
                "inferred": False,
            }
        )
    # Fail closed for weekly totals in unsupported prose, even if another
    # course was extracted successfully. Never let an unrelated pattern hide
    # an omitted assertion, or infer scope from multiple mentioned classes.
    for statement in re.finditer(r"(?:每周|周总课时|周课时)[^。；;\n次]{0,16}节", source):
        if any(m.start() <= statement.start() and m.end() >= statement.end() for m in matches):
            continue
        context = source[max(0, statement.start() - 20) : statement.end() + 12]
        if re.search(r"上限|最多|负载|不超过|容量|申报|工作量", statement.group()):
            continue
        if any(alias in context for alias in SUBJECT_ALIASES) or classes:
            result.setdefault("unresolved", []).append(
                {
                    "field": "course_patterns.weekly_lessons",
                    "reason": (
                        "此周课时表述尚未与课程唯一匹配，请在课程资料中核实班级、科目和总节数："
                        + statement.group()
                    ),
                    "raw_text": context,
                }
            )
    return result
