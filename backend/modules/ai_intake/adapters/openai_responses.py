from __future__ import annotations

import json
from typing import Any

import httpx

from backend.modules.ai_intake.adapters.protocol_base import (
    ProtocolAdapterBase,
    guarded_source,
    openai_model_rows,
)
from backend.modules.ai_intake.adapters.schema_compatibility import (
    supports_strict_schema,
    typed_json_schema,
)
from backend.modules.ai_intake.domain import (
    DiscoveredModel,
    ModelConfiguration,
    ModelUsage,
    StructuredModelResult,
)
from backend.shared.errors import DomainError


class OpenAIResponsesAdapter(ProtocolAdapterBase):
    """Adapter for the OpenAI Responses API."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__(transport)

    def discover_models(self, config: ModelConfiguration) -> list[DiscoveredModel]:
        if not config.models_url:
            return []
        headers = self._headers(
            config,
            auth_header="Authorization",
            auth_value=f"Bearer {config.api_key}",
        )
        response = self._request(
            config,
            "GET",
            config.models_url,
            headers=headers,
        )
        self._raise_for_status(response)
        payload = self._response_json(response)
        return [
            DiscoveredModel(
                id=model_id,
                name=str(item.get("name") or model_id),
                context_length=(
                    int(item["context_length"])
                    if isinstance(item.get("context_length"), int)
                    else None
                ),
            )
            for item in openai_model_rows(payload)
            if (model_id := str(item.get("id") or item.get("name") or "").strip())
        ]

    def structure(
        self,
        config: ModelConfiguration,
        *,
        system_prompt: str,
        source_text: str,
        json_schema: dict[str, Any],
    ) -> StructuredModelResult:
        endpoint = f"{config.base_url.rstrip('/')}/responses"
        output_format: dict[str, Any] | None = None
        system_text = system_prompt
        provider_schema = typed_json_schema(json_schema)
        if config.structured_output != "off":
            if _supports_openai_strict_schema(provider_schema):
                output_format = {
                    "type": "json_schema",
                    "name": "scheduler_structured_result",
                    "strict": True,
                    "schema": provider_schema,
                }
            else:
                # Responses strict mode rejects open objects and optional
                # properties. Keep the native JSON mode and validate the full
                # schema locally instead of retrying another protocol.
                output_format = {"type": "json_object"}
                system_text += "\n\n只返回符合以下 JSON Schema 的 JSON 对象：\n" + json.dumps(
                    provider_schema, ensure_ascii=False
                )
        else:
            system_text += "\n\n只返回符合以下 JSON Schema 的 JSON 对象：\n" + json.dumps(
                provider_schema, ensure_ascii=False
            )
        payload: dict[str, Any] = {
            "model": config.model,
            "input": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": guarded_source(source_text)},
            ],
            "max_output_tokens": config.max_output_tokens,
            "store": False,
        }
        if output_format is not None:
            payload["text"] = {"format": output_format}
        headers = self._headers(
            config,
            auth_header="Authorization",
            auth_value=f"Bearer {config.api_key}",
        )
        response = self._request(config, "POST", endpoint, headers=headers, payload=payload)
        self._raise_for_status(response)
        body = self._response_json(response)
        if body.get("status") == "incomplete":
            details = body.get("incomplete_details") or {}
            if details.get("reason") == "max_output_tokens":
                raise DomainError(
                    "ai.response_truncated",
                    "模型输出被截断，请减少本轮资料或分批输入",
                    status=502,
                )

        output_text = body.get("output_text")
        if not isinstance(output_text, str):
            segments: list[str] = []
            for item in body.get("output") or []:
                if not isinstance(item, dict):
                    continue
                for content in item.get("content") or []:
                    if (
                        isinstance(content, dict)
                        and content.get("type") == "output_text"
                        and isinstance(content.get("text"), str)
                    ):
                        segments.append(content["text"])
            output_text = "\n".join(segments)
        if not output_text:
            raise DomainError(
                "ai.response_invalid",
                "AI 没有返回结构化文本",
                status=502,
            )
        result = self._parse_json_object(output_text)
        self._validate_payload(result, json_schema)
        usage = body.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        return StructuredModelResult(
            payload=result,
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=int(usage.get("total_tokens") or input_tokens + output_tokens),
            ),
            provider_request_id=(
                response.headers.get("x-request-id")
                or response.headers.get("request-id")
                or str(body.get("id") or "")
                or None
            ),
        )


def _supports_openai_strict_schema(schema: dict[str, Any]) -> bool:
    """Check the Responses strict-mode rules before sending the schema upstream."""
    return supports_strict_schema(schema)


def _is_strict_schema_node(node: Any) -> bool:
    return supports_strict_schema(node)
