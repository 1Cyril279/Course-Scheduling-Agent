"""Recover bounded semantic extraction without increasing provider output limits."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator

from backend.modules.ai_intake.domain import ModelConfiguration, ModelUsage, StructuredModelResult
from backend.modules.ai_intake.normalization import normalize_semantic
from backend.modules.ai_intake.ports import LanguageModelPort
from backend.modules.ai_intake.semantic import semantic_json_schema
from backend.shared.errors import DomainError

MAX_BATCH_CALLS = 160
PAGE_SIZE = 8
FIELD_LABELS = {
    "class_groups": "班级",
    "teacher_assignments": "教师",
    "rooms": "教室",
    "course_patterns": "课程需求",
    "activities": "固定活动",
    "rule_intents": "排课规则",
    "students": "学生",
    "schedule_definition": "作息",
    "grouping_policy": "编班政策",
    "schedule_scope": "排课范围",
}


def structure_semantic(
    adapter: LanguageModelPort,
    config: ModelConfiguration,
    *,
    system_prompt: str,
    source_text: str,
    on_progress: Callable[[str], None] | None = None,
) -> StructuredModelResult:
    schema = semantic_json_schema()
    calls = 0
    usages: list[ModelUsage] = []
    request_id: str | None = None

    def request(prompt: str, contract: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls, request_id
        if calls >= MAX_BATCH_CALLS:
            raise DomainError(
                "ai.batch_limit", "资料自动分批次数已达上限，请缩小排课范围后重试", status=502
            )
        calls += 1
        result = adapter.structure(
            config, system_prompt=prompt, source_text=source_text, json_schema=contract
        )
        usages.append(result.usage)
        request_id = result.provider_request_id
        return result.payload

    compact_prompt = system_prompt + (
        "\n使用紧凑 JSON，不缩进、不输出推理或重复原文。"
        "已有草稿仅作为上下文，不重复输出未变化的记录。"
        "相同课程政策可合并class_names，但不能遗漏或合并不同教师、教室的课程。"
    )

    def validate(payload: dict[str, Any], contract: dict[str, Any]) -> None:
        if next(Draft202012Validator(contract).iter_errors(payload), None) is not None:
            raise DomainError("ai.response_schema_invalid", "分批资料未通过结构化校验", status=502)

    def pages(field: str) -> list[Any]:
        rows: list[Any] = []
        seen: set[str] = set()
        size = PAGE_SIZE
        while True:
            if on_progress:
                on_progress(
                    f"正在分批整理{FIELD_LABELS.get(field, '排课资料')} · 已提取 {len(rows)} 条"
                )
            page_schema = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "items": {**schema["properties"][field], "maxItems": size},
                    "has_more": {"type": "boolean"},
                },
                "required": ["items", "has_more"],
            }
            prompt = compact_prompt + (
                f"\n本次只提取 {field} 数组的一页。只输出items和has_more。"
                "先按原始来源顺序列出本轮全部新增或修改记录，顺序在各页必须稳定，"
                f"跳过前 {len(rows)} 条，从第 {len(rows) + 1} 条开始，最多输出 {size} 条。"
                "每条记录必须完整；不能截短记录内部数组。"
                "存在后续记录时has_more=true，全部提取完才为false。"
                "没有本轮事实时返回空items和false。"
            )
            try:
                page = request(prompt, page_schema)
            except DomainError as exc:
                if exc.code != "ai.response_truncated":
                    raise
                if size == 1:
                    raise DomainError(
                        "ai.response_truncated",
                        f"{FIELD_LABELS.get(field, '排课资料')}中单条资料仍超过模型输出额度，"
                        "请缩小该条资料范围",
                        status=502,
                    ) from exc
                size = max(1, size // 2)
                continue
            validate(page, page_schema)
            items = page["items"]
            if not items and (page["has_more"] or rows):
                raise DomainError(
                    "ai.batch_no_progress", "模型分批整理未返回新资料，请重试", status=502
                )
            for item in items:
                key = json.dumps(item, ensure_ascii=False, sort_keys=True)
                if key in seen:
                    raise DomainError(
                        "ai.batch_no_progress", "模型分批整理返回重复资料，请重试", status=502
                    )
                seen.add(key)
            rows.extend(items)
            if not page["has_more"]:
                return rows

    def extract(fields: list[str]) -> dict[str, Any]:
        if on_progress:
            labels = list(dict.fromkeys(FIELD_LABELS.get(field, "排课政策") for field in fields))
            on_progress("正在自动分批整理 · " + "、".join(labels))
        contract = {
            **schema,
            "properties": {field: schema["properties"][field] for field in fields},
            "required": fields,
        }
        prompt = compact_prompt + (
            "\n本次仅输出以下顶层字段："
            + "、".join(fields)
            + "。其他字段由其他批次提取，不得输出；提取这些字段的全部本轮事实。"
        )
        try:
            payload = request(prompt, contract)
        except DomainError as exc:
            if exc.code != "ai.response_truncated":
                raise
            if len(fields) > 1:
                middle = len(fields) // 2
                return {**extract(fields[:middle]), **extract(fields[middle:])}
            field = fields[0]
            if schema["properties"][field].get("type") == "array":
                return {field: pages(field)}
            raise DomainError(
                "ai.response_truncated",
                f"{FIELD_LABELS.get(field, '排课资料')}超过模型输出额度，请缩小该项资料范围",
                status=502,
            ) from exc
        validate(payload, contract)
        return payload

    recovered = False
    try:
        payload = request(compact_prompt, schema)
    except DomainError as exc:
        if exc.code != "ai.response_truncated":
            raise
        recovered = True
        fields = list(schema["properties"])
        middle = len(fields) // 2
        payload = {**extract(fields[:middle]), **extract(fields[middle:])}
    payload = normalize_semantic(payload)
    if recovered:
        validate(payload, schema)
    return StructuredModelResult(
        payload=payload,
        usage=ModelUsage(
            input_tokens=sum(usage.input_tokens for usage in usages),
            output_tokens=sum(usage.output_tokens for usage in usages),
            total_tokens=sum(usage.total_tokens for usage in usages),
        ),
        provider_request_id=request_id,
    )
