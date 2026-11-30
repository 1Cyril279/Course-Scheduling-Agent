from __future__ import annotations

import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator

from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
from backend.modules.ai_intake.adapters.openai_responses import OpenAIResponsesAdapter
from backend.modules.ai_intake.adapters.schema_compatibility import (
    supports_strict_schema,
    typed_json_schema,
)
from backend.modules.ai_intake.domain import ModelConfiguration
from backend.modules.ai_intake.semantic import empty_semantic_draft, semantic_json_schema


def _assert_explicit_types(schema: dict) -> None:
    assert any(key in schema for key in ("type", "anyOf", "$ref")), schema
    for key in ("properties", "$defs", "definitions"):
        for value in schema.get(key, {}).values():
            _assert_explicit_types(value)
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            _assert_explicit_types(schema[key])
    for key in ("anyOf", "oneOf", "allOf"):
        for value in schema.get(key, []):
            _assert_explicit_types(value)


def test_semantic_schema_has_explicit_types_without_mutating_business_contract() -> None:
    original = semantic_json_schema()
    before = deepcopy(original)
    provider = typed_json_schema(original)
    _assert_explicit_types(provider)
    assert provider["properties"]["schema_version"] == {"const": 4, "type": "integer"}
    assert provider["properties"]["schedule_scope"]["properties"]["type"]["type"] == "string"
    assert original == before
    assert not supports_strict_schema(provider)  # Optional fields and open policy objects.


@pytest.mark.parametrize(
    ("schema", "expected_type"),
    [
        ({"const": True}, "boolean"),
        ({"const": False}, "boolean"),
        ({"const": 4}, "integer"),
        ({"const": None}, "null"),
        ({"enum": ["hard", "soft"]}, "string"),
        ({"enum": [1, None]}, ["integer", "null"]),
        ({"enum": [True, 1]}, ["boolean", "integer"]),
    ],
)
def test_type_inference_preserves_const_and_enum_validation(schema, expected_type) -> None:
    provider = typed_json_schema(schema)
    assert provider["type"] == expected_type
    for value in (None, True, False, 1, 4, "hard", "soft", "unknown", 4.5):
        assert Draft202012Validator(schema).is_valid(value) == Draft202012Validator(
            provider
        ).is_valid(value)


@pytest.mark.parametrize("mode", ["auto", "required", "off"])
def test_chat_schema_and_fallback_prompt_match_provider_contract(mode: str) -> None:
    draft = empty_semantic_draft()
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if mode != "off":
            contract = body["response_format"]["json_schema"]
            _assert_explicit_types(contract["schema"])
            assert contract["strict"] is False
        else:
            assert "response_format" not in body
        system_text = body["messages"][0]["content"]
        prompt_schema = json.loads(
            system_text.split("只返回符合以下 JSON Schema 的 JSON 对象：\n")[-1]
        )
        _assert_explicit_types(prompt_schema)
        assert body["max_tokens"] == 4096
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(draft)},
                    }
                ]
            },
        )

    result = OpenAICompatibleAdapter(httpx.MockTransport(handler)).structure(
        ModelConfiguration("http://localhost/v1", "", "test", "test", structured_output=mode),
        system_prompt="整理",
        source_text="本学期全部",
        json_schema=semantic_json_schema(),
    )
    assert result.payload == draft
    assert len(requests) == 1


def test_responses_sends_typed_const_schema_in_strict_mode() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        contract = body["text"]["format"]
        assert contract["strict"] is True
        assert contract["schema"]["properties"]["ok"] == {"const": True, "type": "boolean"}
        return httpx.Response(200, json={"output_text": '{"ok":true}'})

    result = OpenAIResponsesAdapter(httpx.MockTransport(handler)).structure(
        ModelConfiguration("http://localhost/v1", "", "test", "test"),
        system_prompt="test",
        source_text="test",
        json_schema={
            "type": "object",
            "properties": {"ok": {"const": True}},
            "required": ["ok"],
            "additionalProperties": False,
        },
    )
    assert result.payload == {"ok": True}


def test_definitions_are_checked_as_schema_nodes() -> None:
    schema = {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
        "$defs": {"policy": {"type": "object"}},
    }
    assert not supports_strict_schema(schema)
