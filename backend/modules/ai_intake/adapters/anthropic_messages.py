from __future__ import annotations

import json
from typing import Any

from backend.modules.ai_intake.adapters.protocol_base import (
    ProtocolAdapterBase,
    endpoint_under_version,
    guarded_source,
)
from backend.modules.ai_intake.domain import (
    DiscoveredModel,
    ModelConfiguration,
    ModelUsage,
    StructuredModelResult,
)
from backend.shared.errors import DomainError


class AnthropicMessagesAdapter(ProtocolAdapterBase):
    """Adapter for Anthropic's native Messages API."""

    def discover_models(self, config: ModelConfiguration) -> list[DiscoveredModel]:
        if not config.models_url:
            return []
        headers = self._headers(
            config,
            auth_header="x-api-key",
            auth_value=config.api_key,
            extra_headers={"anthropic-version": "2023-06-01"},
        )
        models: list[DiscoveredModel] = []
        after_id: str | None = None
        seen_cursors: set[str] = set()
        for _ in range(20):
            params = {"after_id": after_id} if after_id else None
            response = self._request(
                config,
                "GET",
                config.models_url,
                headers=headers,
                params=params,
            )
            self._raise_for_status(response)
            payload = self._response_json(response)
            entries = payload.get("data") or []
            if isinstance(entries, list):
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    model_id = str(item.get("id") or "").strip()
                    if not model_id:
                        continue
                    context_length = item.get("context_window") or item.get("max_input_tokens")
                    models.append(
                        DiscoveredModel(
                            id=model_id,
                            name=str(item.get("display_name") or model_id),
                            context_length=(
                                int(context_length) if isinstance(context_length, int) else None
                            ),
                        )
                    )
            if not payload.get("has_more"):
                break
            cursor = str(payload.get("last_id") or "")
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            after_id = cursor
        return models

    def structure(
        self,
        config: ModelConfiguration,
        *,
        system_prompt: str,
        source_text: str,
        json_schema: dict[str, Any],
    ) -> StructuredModelResult:
        endpoint = endpoint_under_version(config.base_url, "v1", "/messages")
        payload: dict[str, Any] = {
            "model": config.model,
            "max_tokens": config.max_output_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": guarded_source(source_text)}],
        }
        if config.structured_output != "off":
            if _supports_anthropic_structured_schema(json_schema):
                payload["output_config"] = {
                    "format": {"type": "json_schema", "schema": json_schema}
                }
            else:
                # Anthropic structured outputs reject open objects and numeric
                # constraints. Keep this request on Messages, ask for schema
                # shaped JSON, and enforce the complete original schema locally.
                payload["system"] = _json_schema_prompt(system_prompt, json_schema)
        headers = self._headers(
            config,
            auth_header="x-api-key",
            auth_value=config.api_key,
            extra_headers={"anthropic-version": "2023-06-01"},
        )
        response = self._request(config, "POST", endpoint, headers=headers, payload=payload)
        self._raise_for_status(response)
        body = self._response_json(response)
        if body.get("stop_reason") == "max_tokens":
            raise DomainError(
                "ai.response_truncated",
                "模型输出被截断，请减少本轮资料或分批输入",
                status=502,
            )
        text_parts = [
            str(item.get("text") or "")
            for item in body.get("content") or []
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        if not text_parts:
            raise DomainError(
                "ai.response_invalid",
                "AI 没有返回结构化文本",
                status=502,
            )
        result = self._parse_json_object("\n".join(text_parts))
        self._validate_payload(result, json_schema)
        usage = body.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        input_tokens += int(usage.get("cache_creation_input_tokens") or 0)
        input_tokens += int(usage.get("cache_read_input_tokens") or 0)
        return StructuredModelResult(
            payload=result,
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=input_tokens + output_tokens,
            ),
            provider_request_id=(
                response.headers.get("request-id")
                or response.headers.get("x-request-id")
                or str(body.get("id") or "")
                or None
            ),
        )


_ANTHROPIC_SUPPORTED_SCHEMA_KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "anyOf",
    "default",
    "description",
    "format",
    "minItems",
}
_ANTHROPIC_SUPPORTED_FORMATS = {
    "date-time",
    "time",
    "date",
    "duration",
    "email",
    "hostname",
    "uri",
    "ipv4",
    "ipv6",
    "uuid",
}
_ANTHROPIC_JSON_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def _supports_anthropic_structured_schema(schema: dict[str, Any]) -> bool:
    """Conservatively gate JSON Schema features supported by Anthropic's API."""
    optional_parameters = 0
    union_parameters = 0

    def visit(node: Any, ancestors: frozenset[int]) -> bool:
        nonlocal optional_parameters, union_parameters
        if not isinstance(node, dict) or id(node) in ancestors:
            return False
        if any(key not in _ANTHROPIC_SUPPORTED_SCHEMA_KEYWORDS for key in node):
            return False

        schema_types = node.get("type")
        if isinstance(schema_types, list):
            if len(schema_types) < 2 or not all(
                isinstance(item, str) and item in _ANTHROPIC_JSON_TYPES for item in schema_types
            ):
                return False
            union_parameters += 1
        elif schema_types is not None and (
            not isinstance(schema_types, str) or schema_types not in _ANTHROPIC_JSON_TYPES
        ):
            return False

        properties = node.get("properties")
        if properties is not None and not isinstance(properties, dict):
            return False
        is_object = (
            schema_types == "object"
            or isinstance(schema_types, list)
            and "object" in schema_types
            or properties is not None
            or "additionalProperties" in node
        )
        if "required" in node and not is_object:
            return False
        if is_object:
            if node.get("additionalProperties") is not False:
                return False
            if properties is None:
                properties = {}
            if not isinstance(properties, dict):
                return False
            required = node.get("required", [])
            if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
                return False
            if not set(required).issubset(properties):
                return False
            optional_parameters += len(properties) - len(required)

        if "anyOf" in node:
            union_parameters += 1
        if "enum" in node:
            enum_values = node["enum"]
            if not isinstance(enum_values, list) or any(
                not isinstance(value, (str, int, float, bool)) and value is not None
                for value in enum_values
            ):
                return False
        if "const" in node and not (
            isinstance(node["const"], (str, int, float, bool)) or node["const"] is None
        ):
            return False
        if "format" in node and node["format"] not in _ANTHROPIC_SUPPORTED_FORMATS:
            return False
        if "minItems" in node and not (
            type(node["minItems"]) is int and node["minItems"] in (0, 1)
        ):
            return False

        if optional_parameters > 24 or union_parameters > 16:
            return False

        next_ancestors = ancestors | {id(node)}
        if not all(visit(child, next_ancestors) for child in (properties or {}).values()):
            return False
        if "items" in node and (
            not isinstance(node["items"], dict) or not visit(node["items"], next_ancestors)
        ):
            return False
        if "anyOf" in node:
            variants = node["anyOf"]
            if (
                not isinstance(variants, list)
                or not variants
                or not all(visit(child, next_ancestors) for child in variants)
            ):
                return False
        return True

    return visit(schema, frozenset())


def _json_schema_prompt(system_prompt: str, schema: dict[str, Any]) -> str:
    return (
        system_prompt
        + "\n\n只返回一个符合以下 JSON Schema 的 JSON 对象；不要输出 Markdown 代码围栏或额外说明。"
        + "服务会在本地按完整 Schema 校验结果：\n"
        + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    )
