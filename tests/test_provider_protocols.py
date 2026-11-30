from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from backend.modules.ai_intake.adapters.factory import adapter_for_protocol
from backend.modules.ai_intake.adapters.gemini_generate_content import _gemini_schema
from backend.modules.ai_intake.domain import AIProtocol, ModelConfiguration
from backend.modules.ai_intake.semantic import empty_semantic_draft, semantic_json_schema
from backend.shared.errors import DomainError

MODEL_ID = "unit-model"
SYSTEM_PROMPT = "Return structured data."
SOURCE_TEXT = "Please return the requested object."
JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}

PROTOCOLS = [
    pytest.param(AIProtocol.OPENAI_CHAT, id="openai-chat"),
    pytest.param(AIProtocol.OPENAI_RESPONSES, id="openai-responses"),
    pytest.param(AIProtocol.ANTHROPIC_MESSAGES, id="anthropic-messages"),
    pytest.param(AIProtocol.GEMINI_GENERATE_CONTENT, id="gemini-generate-content"),
]


def test_gemini_v4_schema_keeps_nullable_and_open_objects() -> None:
    schema = _gemini_schema(semantic_json_schema())
    assert schema["properties"]["schedule_scope"]["type"] == ["object", "null"]
    assert schema["properties"]["teacher_assignments"]["items"]["properties"]["weekly_capacity"][
        "type"
    ] == ["integer", "null"]
    assert (
        schema["properties"]["rule_intents"]["items"]["anyOf"][0]["properties"]["parameters"][
            "additionalProperties"
        ]
        is False
    )
    assert schema["properties"]["schema_version"]["enum"] == [4]


def configuration(
    protocol: AIProtocol,
    *,
    models_url: str = "https://model.example/catalog",
    retry_count: int = 1,
) -> ModelConfiguration:
    base_url = (
        "https://model.example/v1beta"
        if protocol == AIProtocol.GEMINI_GENERATE_CONTENT
        else "https://model.example/v1"
    )
    return ModelConfiguration(
        base_url=base_url,
        models_url=models_url,
        model=MODEL_ID,
        api_key="test-secret",
        timeout_seconds=2,
        retry_count=retry_count,
        protocol=protocol,
    )


def generation_path(protocol: AIProtocol) -> str:
    if protocol == AIProtocol.OPENAI_CHAT:
        return "/v1/chat/completions"
    if protocol == AIProtocol.OPENAI_RESPONSES:
        return "/v1/responses"
    if protocol == AIProtocol.ANTHROPIC_MESSAGES:
        return "/v1/messages"
    return f"/v1beta/models/{quote(MODEL_ID, safe='')}:generateContent"


def successful_payload(protocol: AIProtocol, value: dict[str, Any]) -> dict[str, Any]:
    content = json.dumps(value)
    if protocol == AIProtocol.OPENAI_CHAT:
        return {
            "id": "chatcmpl-test",
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        }
    if protocol == AIProtocol.OPENAI_RESPONSES:
        return {
            "id": "resp-test",
            "output_text": content,
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        }
    if protocol == AIProtocol.ANTHROPIC_MESSAGES:
        return {
            "id": "msg-test",
            "content": [{"type": "text", "text": content}],
            "usage": {"input_tokens": 5, "output_tokens": 3},
        }
    return {
        "candidates": [{"content": {"parts": [{"text": content}]}}],
        "usageMetadata": {
            "promptTokenCount": 5,
            "candidatesTokenCount": 3,
            "totalTokenCount": 8,
        },
    }


def model_catalog(protocol: AIProtocol) -> dict[str, Any]:
    if protocol in {AIProtocol.OPENAI_CHAT, AIProtocol.OPENAI_RESPONSES}:
        return {"data": [{"id": MODEL_ID, "name": "Unit Model"}]}
    if protocol == AIProtocol.ANTHROPIC_MESSAGES:
        return {"data": [{"id": MODEL_ID, "display_name": "Unit Model"}]}
    return {
        "models": [
            {"name": f"models/{MODEL_ID}", "baseModelId": MODEL_ID, "displayName": "Unit Model"}
        ]
    }


def assert_authentication(request: httpx.Request, protocol: AIProtocol) -> None:
    if protocol in {AIProtocol.OPENAI_CHAT, AIProtocol.OPENAI_RESPONSES}:
        assert request.headers["authorization"] == "Bearer test-secret"
    elif protocol == AIProtocol.ANTHROPIC_MESSAGES:
        assert request.headers["x-api-key"] == "test-secret"
        assert request.headers["anthropic-version"] == "2023-06-01"
    else:
        assert request.headers["x-goog-api-key"] == "test-secret"


def assert_structured_request(
    request: httpx.Request,
    protocol: AIProtocol,
    *,
    system_prompt: str = SYSTEM_PROMPT,
    expected_schema: dict[str, Any] | None = None,
) -> None:
    assert request.url.path == generation_path(protocol)
    assert_authentication(request, protocol)
    payload = json.loads(request.content)
    if protocol == AIProtocol.OPENAI_CHAT:
        assert payload["messages"][0]["role"] == "system"
        assert payload["messages"][0]["content"].startswith(system_prompt)
        assert "只返回符合以下 JSON Schema 的 JSON 对象" in payload["messages"][0]["content"]
        schema = payload["response_format"]["json_schema"]["schema"]
    elif protocol == AIProtocol.OPENAI_RESPONSES:
        assert payload["input"][0] == {"role": "system", "content": system_prompt}
        schema = payload["text"]["format"]["schema"]
    elif protocol == AIProtocol.ANTHROPIC_MESSAGES:
        assert payload["system"] == system_prompt
        schema = payload["output_config"]["format"]["schema"]
    else:
        assert payload["systemInstruction"]["parts"][0]["text"] == system_prompt
        gemini_schema = payload["generationConfig"]["responseJsonSchema"]
        assert gemini_schema["type"] == "object"
        assert gemini_schema["required"] == ["ok"]
        assert gemini_schema["properties"]["ok"]["type"] == "boolean"
        schema = gemini_schema
    if expected_schema is not None and protocol != AIProtocol.GEMINI_GENERATE_CONTENT:
        assert schema == expected_schema
    else:
        assert schema["type"] == "object"
        assert "ok" in schema["properties"]


def structured_request(
    transport: httpx.BaseTransport,
    protocol: AIProtocol,
    *,
    models_url: str = "https://model.example/catalog",
    retry_count: int = 1,
) -> Any:
    config = configuration(protocol, models_url=models_url, retry_count=retry_count)
    adapter = adapter_for_protocol(protocol, transport=transport)
    return adapter.structure(
        config,
        system_prompt=SYSTEM_PROMPT,
        source_text=SOURCE_TEXT,
        json_schema=JSON_SCHEMA,
    )


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_protocol_discovers_models_and_returns_validated_structure(protocol: AIProtocol) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            assert request.url.host == "model.example"
            assert request.url.path == "/catalog"
            assert_authentication(request, protocol)
            return httpx.Response(200, json=model_catalog(protocol))
        assert_structured_request(request, protocol, expected_schema=JSON_SCHEMA)
        return httpx.Response(200, json=successful_payload(protocol, {"ok": True}))

    config = configuration(protocol)
    adapter = adapter_for_protocol(protocol, transport=httpx.MockTransport(handler))

    models = adapter.discover_models(config)
    assert [(model.id, model.name) for model in models] == [(MODEL_ID, "Unit Model")]

    result = adapter.structure(
        config,
        system_prompt=SYSTEM_PROMPT,
        source_text=SOURCE_TEXT,
        json_schema=JSON_SCHEMA,
    )
    assert result.payload == {"ok": True}
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (
        5,
        3,
        8,
    )
    assert len(seen) == 2


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_connection_allows_manual_model_when_catalog_is_not_provided(
    protocol: AIProtocol,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "POST"
        assert_structured_request(
            request,
            protocol,
            system_prompt="仅返回结构化结果，不要推理。",
        )
        return httpx.Response(200, json=successful_payload(protocol, {"ok": True}))

    config = configuration(protocol, models_url="")
    adapter = adapter_for_protocol(protocol, transport=httpx.MockTransport(handler))

    result = adapter.test_connection(config)

    assert result["ok"] is True
    assert result["structured_ok"] is True
    assert result["model_catalog_status"] == "not_provided"
    assert result["model_count"] == 0
    assert result["selected_model_available"] is False
    assert len(seen) == 1


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_connection_reports_catalog_failure_but_tests_selected_model(protocol: AIProtocol) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(404, json={"message": "catalog is unavailable"})
        assert_structured_request(
            request,
            protocol,
            system_prompt="仅返回结构化结果，不要推理。",
        )
        return httpx.Response(200, json=successful_payload(protocol, {"ok": True}))

    config = configuration(protocol)
    adapter = adapter_for_protocol(protocol, transport=httpx.MockTransport(handler))

    result = adapter.test_connection(config)

    assert result["ok"] is True
    assert result["structured_ok"] is True
    assert result["model_catalog_status"] == "unavailable"
    assert result["selected_model_available"] is False
    assert [request.method for request in seen] == ["GET", "POST"]


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_transient_server_failure_retries_same_protocol(protocol: AIProtocol) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert_structured_request(request, protocol, expected_schema=JSON_SCHEMA)
        if len(seen) == 1:
            return httpx.Response(503, json={"message": "try again"})
        return httpx.Response(200, json=successful_payload(protocol, {"ok": True}))

    result = structured_request(
        httpx.MockTransport(handler), protocol, models_url="", retry_count=1
    )

    assert result.payload == {"ok": True}
    assert len(seen) == 2
    assert {request.url.path for request in seen} == {generation_path(protocol)}


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_authentication_failure_does_not_retry_or_switch_protocol(protocol: AIProtocol) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401, json={"message": "invalid key"})

    with pytest.raises(DomainError) as caught:
        structured_request(httpx.MockTransport(handler), protocol, models_url="", retry_count=2)

    assert caught.value.code == "ai.upstream_auth"
    assert len(seen) == 1
    assert seen[0].url.path == generation_path(protocol)


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_provider_response_must_pass_local_json_schema(protocol: AIProtocol) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert_structured_request(request, protocol)
        return httpx.Response(200, json=successful_payload(protocol, {"ok": "false"}))

    with pytest.raises(DomainError) as caught:
        structured_request(httpx.MockTransport(handler), protocol, models_url="")

    assert caught.value.code == "ai.response_schema_invalid"
    # The legacy Chat adapter repairs one invalid schema response. Native
    # protocols reject the invalid result immediately after local validation.
    assert len(seen) == (2 if protocol == AIProtocol.OPENAI_CHAT else 1)


def test_legacy_configuration_defaults_to_chat_completions_and_keeps_schema_fallback() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test-secret"
        payload = json.loads(request.content)
        seen.append(payload)
        if len(seen) < 3:
            return httpx.Response(400, json={"error": {"message": "JSON mode unsupported"}})
        return httpx.Response(200, json=successful_payload(AIProtocol.OPENAI_CHAT, {"ok": True}))

    # Old stored snapshots do not contain a protocol field.
    config = ModelConfiguration(
        base_url="https://model.example/v1",
        models_url="https://model.example/catalog",
        model=MODEL_ID,
        api_key="test-secret",
    )
    assert config.protocol == AIProtocol.OPENAI_CHAT
    adapter = adapter_for_protocol(config.protocol, transport=httpx.MockTransport(handler))

    result = adapter.structure(
        config,
        system_prompt=SYSTEM_PROMPT,
        source_text=SOURCE_TEXT,
        json_schema=JSON_SCHEMA,
    )

    assert result.payload == {"ok": True}
    assert len(seen) == 3
    assert seen[0]["response_format"]["type"] == "json_schema"
    assert seen[1]["response_format"]["type"] == "json_object"
    assert "response_format" not in seen[2]


def test_anthropic_v4_schema_uses_json_prompt_and_full_local_validation() -> None:
    config = configuration(AIProtocol.ANTHROPIC_MESSAGES, models_url="")
    draft = empty_semantic_draft()
    draft["evidence"] = [
        {
            "source_ref": "message-1",
            "fact_ref": "teacher-capacity",
            "confidence": 2,
            "inferred": False,
        }
    ]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "test-secret"
        payload = json.loads(request.content)
        assert "output_config" not in payload
        assert "只返回一个符合以下 JSON Schema 的 JSON 对象" in payload["system"]
        assert '"maximum":1' in payload["system"]
        assert '"block_occurrences_per_week"' in payload["system"]
        return httpx.Response(
            200,
            json=successful_payload(AIProtocol.ANTHROPIC_MESSAGES, draft),
        )

    adapter = adapter_for_protocol(
        AIProtocol.ANTHROPIC_MESSAGES,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(DomainError) as caught:
        adapter.structure(
            config,
            system_prompt=SYSTEM_PROMPT,
            source_text=SOURCE_TEXT,
            json_schema=semantic_json_schema(),
        )

    assert caught.value.code == "ai.response_schema_invalid"
    assert len(seen) == 1
