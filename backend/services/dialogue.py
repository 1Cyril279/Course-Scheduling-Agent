"""Deterministic, versioned conversation state. No model can mark facts confirmed."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from backend.modules.ai_intake.semantic import empty_semantic_draft

SECTIONS = (
    "class_groups",
    "teacher_assignments",
    "rooms",
    "course_patterns",
    "activities",
    "rule_intents",
    "students",
)


def declines_new_grouping(source: str) -> bool:
    return bool(
        re.search(
            r"(?:不需要|不|无需|不用)\s*(?:走班|自动编班|重新编班)"
            r"|不(?:新增|新建)[^。；;！？!?\n]{0,24}(?:走班|教学班)"
            r"|(?:取消|撤回)[^。；;！？!?\n]{0,12}(?:自动编班|走班编班)",
            source,
        )
    )


def reuses_schedule(source: str) -> bool:
    return bool(re.search(r"(?:使用|沿用|复用).{0,10}(?:现有|已有|当前).{0,4}作息", source))


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def row_identity(section: str, row: dict[str, Any]) -> str:
    keys = {
        "class_groups": ("grade", "class_names"),
        "teacher_assignments": ("teacher_name", "employee_no", "grade", "subject_name"),
        "rooms": ("name",),
        "course_patterns": ("class_names", "subject_name"),
        "activities": ("name",),
        "rule_intents": ("rule_type", "course_refs"),
        "students": ("student_no",),
    }[section]
    return digest({key: row.get(key) for key in keys})[:20]


def merge_draft(
    previous: dict[str, Any], incoming: dict[str, Any], *, source: str, message_id: str
) -> dict[str, Any]:
    """Upsert mentioned facts; omission and null never erase existing facts."""
    result = {**empty_semantic_draft(), **copy.deepcopy(previous)}
    changes: list[dict[str, Any]] = []
    explicit_change = bool(
        re.search(
            r"改为|改成|更正|纠正|取消|删除|撤回|不是|调整为|调整到|修改|按刚才说的"
            r"|采用|核实|更新为|以.{0,20}为准|按\s*\d+\s*(?:人|节).{0,8}更新",
            source,
        )
    )
    corrected_fields: set[str] = set()
    conflicts: list[dict[str, Any]] = []
    for section in SECTIONS:
        rows = {row_identity(section, row): copy.deepcopy(row) for row in previous.get(section, [])}
        for raw in incoming.get(section, []):
            row = copy.deepcopy(raw)
            key = row_identity(section, row)
            if section == "teacher_assignments" and key not in rows:
                matches = [
                    candidate_key
                    for candidate_key, candidate in rows.items()
                    if all(
                        row.get(field) in (None, "")
                        or candidate.get(field) in (None, "")
                        or row[field] == candidate[field]
                        for field in ("teacher_name", "employee_no", "grade", "subject_name")
                    )
                ]
                if len(matches) > 1:
                    conflicts.append(
                        {
                            "field": "teacher_assignments.identity",
                            "reason": "同名教师有多个匹配，请补充工号和年级。",
                            "raw_text": source,
                        }
                    )
                    continue
                if matches:
                    key = matches[0]
            old = rows.get(key, {})
            for field, value in row.items():
                clearing_preferences = (
                    field in {"time_preferences", "preferred_slots", "unavailable_slots"}
                    and explicit_change
                    and value in ({}, [])
                )
                if value is None or (value == [] and not clearing_preferences) or value == "":
                    continue
                if field in old and old[field] not in (None, [], "") and old[field] != value:
                    if not explicit_change and field not in {"class_names", "selections"}:
                        conflicts.append(
                            {
                                "field": f"{section}.{key}.{field}",
                                "reason": f"已有值 {old[field]}，新值 {value}，请明确更正或保留。",
                                "raw_text": source,
                            }
                        )
                        continue
                if (
                    field in {"class_names", "selections"}
                    and isinstance(value, list)
                    and not explicit_change
                ):
                    value = list(dict.fromkeys([*old.get(field, []), *value]))
                if old.get(field) != value:
                    changes.append(
                        {
                            "section": section,
                            "key": key,
                            "field": field,
                            "before": old.get(field),
                            "after": value,
                            "source_message_id": message_id,
                            "state": "proposed",
                        }
                    )
                old[field] = value
                if explicit_change:
                    corrected_fields.add(f"{section}.{key}.{field}")
            # Retain null fields in first creation so review is explicit.
            rows[key] = {**row, **old}
        for deletion in incoming.get("deletions", []):
            if deletion.get("section") != section:
                continue
            if not explicit_change:
                conflicts.append(
                    {
                        "field": section,
                        "reason": "删除事实需要明确的删除或撤回指令。",
                        "raw_text": source,
                    }
                )
                continue
            match = deletion.get("match", {})
            if not match:
                continue
            for key, row in list(rows.items()):
                if all(row.get(k) == v for k, v in match.items()):
                    del rows[key]
                    changes.append(
                        {
                            "section": section,
                            "key": key,
                            "operation": "delete",
                            "before": row,
                            "source_message_id": message_id,
                            "state": "proposed",
                        }
                    )
        result[section] = list(rows.values())
    result["schema_version"] = incoming.get("schema_version", previous.get("schema_version", 4))
    result["evidence"] = [*previous.get("evidence", []), *incoming.get("evidence", [])]
    result["notes"] = incoming.get("notes", [])
    result["unresolved"] = [
        *(
            item
            for item in previous.get("unresolved", [])
            if item.get("field") not in incoming.get("resolved_fields", [])
            and not (
                item.get("field") in corrected_fields
                and str(item.get("reason", "")).startswith("已有值 ")
            )
        ),
        *incoming.get("unresolved", []),
        *conflicts,
    ]
    result["unresolved"] = list({digest(item): item for item in result["unresolved"]}.values())
    for key in (
        "schedule_definition",
        "grouping_policy",
        "reviewed_categories",
        "schedule_scope",
        "course_priority_scheme",
        "additional_restrictions_confirmed",
    ):
        value = incoming.get(key)
        if key == "additional_restrictions_confirmed" and value is False:
            continue
        if value:
            result[key] = (
                list(dict.fromkeys([*previous.get(key, []), *value]))
                if key == "reviewed_categories"
                else value
            )
    # Null/omission normally preserves facts, but an explicit user refusal
    # cancels a pending proposal even when the model only returns a null delta.
    if declines_new_grouping(source):
        result["grouping_policy"] = None
    if reuses_schedule(source):
        result["schedule_definition"] = None
    result["_changes"] = [*previous.get("_changes", []), *changes]
    result["_revision"] = int(previous.get("_revision", 0)) + 1
    return result


def guard_extraction(
    draft: dict[str, Any], source: str, *, capacity_answer_expected: bool = False
) -> dict[str, Any]:
    result = copy.deepcopy(draft)
    unresolved = list(result.get("unresolved", []))
    if declines_new_grouping(source):
        result["grouping_policy"] = None
    if re.search(r"无连堂规则|不安排连堂|不需要连堂", source) or (
        re.search(r"每次\s*(?:1|一)\s*节|每次单节", source)
        and not re.search(r"连堂|连排|连续(?:上)?\s*(?:2|两|二|3|三)\s*节", source)
    ):
        result["rule_intents"] = [
            r for r in result.get("rule_intents", []) if r.get("rule_type") != "consecutive"
        ]
    if re.search(r"无额外限制|没有其他限制|无其他限制", source):
        result["additional_restrictions_confirmed"] = True
    if reuses_schedule(source) or not re.search(
        r"作息|上课时间|课长|课间|每天[^。；;\n]{0,12}\d+\s*节|每日[^。；;\n]{0,12}\d+\s*节",
        source,
    ):
        result["schedule_definition"] = None
    if not re.search(r"每天|每日|同一天|一天|单日|日课时|日上限", source):
        result["rule_intents"] = [
            rule
            for rule in result.get("rule_intents", [])
            if rule.get("rule_type") != "daily_maximum"
        ]
    if re.search(r"(?:无|没有|不设).{0,8}课程重要性|沿用.{0,8}重要性", source):
        result["course_priority_scheme"] = None
    explicit_reviews = {
        "teacher_limits": r"教师(?:负载|限制|周课时上限)",
        "room_policy": r"教室(?:分配|容量)",
        "preferences": r"软偏好|(?:无|没有)课程.{0,10}(?:时间)?偏好",
        "walking": r"不需要走班|不走班|不新增走班|走班配置",
        "scope": r"排课范围|范围仅|生效",
    }
    if re.search(r"已确认|均确认|无额外限制", source):
        result["reviewed_categories"] = list(
            dict.fromkeys(
                [
                    *result.get("reviewed_categories", []),
                    *(
                        key
                        for key, pattern in explicit_reviews.items()
                        if re.search(pattern, source)
                    ),
                ]
            )
        )
    if result.get("schedule_scope"):
        scope = result["schedule_scope"]
        # A whole-term date range does not imply a whole-school audience.
        # Recover only class names explicitly present in the user's restriction.
        names = scope.get("class_names") or []
        restricted_names = [
            name
            for name in names
            if re.search(
                r"(?:只排|只给|仅排|仅给|范围(?:仅|只)?(?:为|是)?)\s*" + re.escape(str(name)),
                source,
            )
        ]
        if (
            restricted_names
            and all(str(name) in source for name in names)
            and not re.search(r"全校(?:全部)?(?:排课|班级)", source)
        ):
            scope["type"] = "class"
        if not re.search(
            r"范围|本学期|整个学期|整学期|全学期|全校排课|生效|起止|从.{1,30}到",
            source,
        ):
            result["schedule_scope"] = None
        elif result["schedule_scope"].get("all_term") and not re.search(
            r"本学期.{0,8}全部|全部.{0,8}本学期|整个学期|整学期|全学期", source
        ):
            result["schedule_scope"]["all_term"] = False
    if result.get("additional_restrictions_confirmed") and not re.search(
        r"无额外限制|无特殊要求|没有其他限制|无其他限制", source
    ):
        result["additional_restrictions_confirmed"] = False
    if not re.search(r"全部.{0,12}(确认|无特殊)|按现有设置|无特殊要求|无额外限制", source):
        category_evidence = {
            "teacher_limits": r"教师|老师|容量|负载|课时上限",
            "room_policy": r"教室|教室容量|固定教室",
            "preferences": r"偏好|重要性|优先|上午|下午|时段",
            "walking": r"走班|选科",
            "scope": r"范围|本学期|整个学期|整学期|全学期|全部|生效|日期",
        }
        result["reviewed_categories"] = [
            category
            for category in result.get("reviewed_categories", [])
            if re.search(category_evidence.get(category, r"$^"), source)
        ]
    for row in result.get("teacher_assignments", []):
        if row.get("allow_double_period") is not None and not re.search(
            r"(?:教师|老师|"
            + re.escape(str(row.get("teacher_name") or "未指定教师"))
            + r").{0,16}(?:不允许|允许|禁止|可以|不能).{0,6}连堂",
            source,
        ):
            row["allow_double_period"] = None
        teacher_name = str(row.get("teacher_name") or "").strip()
        short_named_capacity = bool(
            teacher_name
            and re.fullmatch(
                rf"\s*{re.escape(teacher_name)}\s*(?:(?:每周|周课时)\s*)?"
                r"(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*节(?:课)?\s*[。！!]?\s*",
                source,
            )
        )
        bare_capacity_answer = bool(
            capacity_answer_expected
            and len(result.get("teacher_assignments", [])) == 1
            and re.fullmatch(
                r"\s*(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*节(?:课)?\s*[。！!]?\s*",
                source,
            )
        )
        if row.get("weekly_capacity") is not None and not (
            re.search(r"最多|上限|负载|不超过|至多|最大|容量", source)
            or short_named_capacity
            or bare_capacity_answer
        ):
            row["weekly_capacity"] = None
        if row.get("unavailable_slots") and re.search(
            r"(?:节次|时间|下午|上午).{0,10}(?:未定|未知|不确定|尚未确定|待定)", source
        ):
            row["unavailable_slots"] = []
            unresolved.append(
                {
                    "field": "teacher.unavailable_slots",
                    "reason": "不可排时间尚未明确，请提供具体星期和节次。",
                    "raw_text": source,
                }
            )
    for row in result.get("course_patterns", []):
        subject = str(row.get("subject_name") or "")
        if subject and re.search(
            re.escape(subject) + r".{0,20}(?:课时|每周|周次数).{0,12}(?:待定|未定|未知|尚未确定)",
            source,
        ):
            row["weekly_lessons"] = None
            unresolved.append(
                {
                    "field": "course.weekly_lessons",
                    "reason": f"{subject}周课时明确待定，请确认正式数值，不能沿用历史课时。",
                    "raw_text": source,
                }
            )
    result["unresolved"] = unresolved
    return result


def question_queue(
    findings: list[dict[str, Any]], previous: dict[str, Any], fact_digest: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ordered = sorted(
        findings,
        key=lambda f: (
            0
            if any(x in f["code"] for x in ("conflict", "ambiguous", "invalid", "out_of_range"))
            else 1
            if not f["code"].startswith(("review.", "restrictions."))
            else 2,
            f["code"],
            f["detail"],
        ),
    )
    counts: dict[str, int] = {}
    questions = []
    for item in ordered:
        key = digest([item["code"], item["detail"]])[:20]
        count = int(previous.get("counts", {}).get(key, 0)) + 1
        counts[key] = count
        questions.append(
            {
                "id": key,
                "code": item["code"],
                "question": item["detail"],
                "reason": item["title"],
                "fields": item.get("fields", []),
                "sources": item.get("sources", []),
                "related_entities": item.get("related_entities", []),
                "kind": item.get("kind", "data_clarification"),
                "options": item.get("options", []),
                "required": True,
                "attempts": count,
                "needs_manual_edit": count >= 3,
                "example": "请填写具体对象和数值；也可在右侧编辑草稿后重新检查。"
                if count >= 3
                else "",
            }
        )
    return questions[:3], {
        "counts": counts,
        "fact_digest": fact_digest,
        "unresolved_count": len(questions),
    }
