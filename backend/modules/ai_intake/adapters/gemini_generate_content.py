from __future__ import annotations

from typing import Any
from urllib.parse import quote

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


class GeminiGenerateContentAdapter(ProtocolAdapterBase):
    """Adapter for Google's Gemini generateContent REST API."""

    def _google_headers(self, config: ModelConfiguration) -> dict[str, str]:
        return self._headers(
            config,
            auth_header="x-goog-api-key",
            auth_value=config.api_key,
        )

    def discover_models(self, config: ModelConfiguration) -> list[DiscoveredModel]:
        if not config.models_url:
            return []
        headers = self._google_headers(config)
        models: list[DiscoveredModel] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(20):
            params = {"pageToken": page_token} if page_token else None
            response = self._request(
                config,
                "GET",
                config.models_url,
                headers=headers,
                params=params,
            )
            self._raise_for_status(response)
            payload = self._response_json(response)
            entries = payload.get("models") or []
            if isinstance(entries, list):
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    supported = item.get("supportedGenerationMethods") or []
                    if supported and "generateContent" not in supported:
                        continue
                    name = str(item.get("name") or "").strip()
                    model_id = str(item.get("baseModelId") or name.removeprefix("models/")).strip()
                    if not model_id:
                        continue
                    input_tokens = item.get("inputTokenLimit")
                    models.append(
                        DiscoveredModel(
                            id=model_id,
                            name=str(item.get("displayName") or model_id),
                            context_length=(
                                int(input_tokens) if isinstance(input_tokens, int) else None
                            ),
                            supported_parameters=tuple(str(value) for value in supported),
                        )
                    )
            token = str(payload.get("nextPageToken") or "")
            if not token or token in seen_tokens:
                break
            seen_tokens.add(token)
            page_token = token
        return models

    def structure(
        self,
        config: ModelConfiguration,
        *,
        system_prompt: str,
        source_text: str,
        json_schema: dict[str, Any],
    ) -> StructuredModelResult:
        model = config.model.strip().removeprefix("models/")
        if not model:
            raise DomainError("ai.model_required", "请先选择模型", status=409)
        path_model = quote(model, safe="-._~")
        endpoint = endpoint_under_version(
            config.base_url,
            "v1beta",
            f"/models/{path_model}:generateContent",
        )
        generation_config: dict[str, Any] = {
            "temperature": config.temperature,
            "maxOutputTokens": config.max_output_tokens,
        }
        if config.structured_output != "off":
            generation_config["responseMimeType"] = "application/json"
            generation_config["responseJsonSchema"] = _gemini_schema(json_schema)
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": guarded_source(source_text)}],
                }
            ],
            "generationConfig": generation_config,
        }
        response = self._request(
            config,
            "POST",
            endpoint,
            headers=self._google_headers(config),
            payload=payload,
        )
        self._raise_for_status(response)
        body = self._response_json(response)
        candidates = body.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            raise DomainError(
                "ai.response_invalid",
                "AI 没有返回结构化文本",
                status=502,
            )
        candidate = candidates[0]
        finish_reason = str(candidate.get("finishReason") or "").upper()
        if finish_reason in {"MAX_TOKENS", "MAX_OUTPUT_TOKENS"}:
            raise DomainError(
                "ai.response_truncated",
                "模型输出被截断，请减少本轮资料或分批输入",
                status=502,
            )
        content = candidate.get("content") or {}
        parts = content.get("parts", []) if isinstance(content, dict) else []
        text_parts = [
            str(item.get("text") or "")
            for item in parts
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        if not text_parts:
            raise DomainError(
                "ai.response_invalid",
                "AI 没有返回结构化文本",
                status=502,
            )
        result = self._parse_json_object("\n".join(text_parts))
        self._validate_payload(result, json_schema)
        usage = body.get("usageMetadata") or {}
        input_tokens = int(usage.get("promptTokenCount") or 0)
        output_tokens = int(usage.get("candidatesTokenCount") or 0)
        return StructuredModelResult(
            payload=result,
            usage=ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=int(usage.get("totalTokenCount") or input_tokens + output_tokens),
            ),
            provider_request_id=(
                response.headers.get("x-request-id") or str(body.get("responseId") or "") or None
            ),
        )


def _gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert JSON Schema details Gemini does not accept while validating locally in full."""
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "const":
            if value is not None:
                result["enum"] = [value]
                if isinstance(value, bool):
                    result["type"] = "boolean"
                elif isinstance(value, str):
                    result["type"] = "string"
                elif isinstance(value, int):
                    result["type"] = "integer"
                elif isinstance(value, float):
                    result["type"] = "number"
            continue
        if key == "properties" and isinstance(value, dict):
            result[key] = {
                name: _gemini_schema(item) if isinstance(item, dict) else item
                for name, item in value.items()
            }
            continue
        if key in {"items", "additionalItems", "contains", "not", "if", "then", "else"}:
            if isinstance(value, dict):
                result[key] = _gemini_schema(value)
            continue
        if key in {"anyOf", "oneOf", "allOf"} and isinstance(value, list):
            result["anyOf" if key == "oneOf" else key] = [
                _gemini_schema(item) if isinstance(item, dict) else item for item in value
            ]
            continue
        result[key] = value
    return result
