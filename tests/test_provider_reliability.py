from __future__ import annotations

import json

import httpx
import pytest

from backend.modules.ai_intake.adapters.openai_compatible import (
    OpenAICompatibleAdapter,
    _schema_errors,
    validate_outbound_url,
)
from backend.modules.ai_intake.domain import ModelConfiguration
from backend.shared.errors import DomainError


def test_internal_and_plain_http_endpoints_are_accepted() -> None:
    # School-deployed models commonly sit on a private address over plain HTTP.
    # No allowlist or per-host configuration is required.
    for url in (
        "http://10.177.81.147/v1",
        "http://127.0.0.1:8000/v1",
        "http://192.168.1.50:11434/v1",
        "https://api.example.com/v1",
    ):
        assert validate_outbound_url(url) == url.rstrip("/")


def test_endpoint_format_is_still_checked() -> None:
    for url in ("ftp://example.com/v1", "http://", "http://user:pass@example.com/v1"):
        with pytest.raises(DomainError):
            validate_outbound_url(url)


def test_full_schema_ranges_are_checked() -> None:
    assert _schema_errors(
        {"confidence": 2},
        {"type": "object", "properties": {"confidence": {"type": "number", "maximum": 1}}},
    )


def test_truncation_preserves_configured_budget_and_thinking_parameter() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length" if len(requests) == 1 else "stop",
                        "message": {"content": '{"ok":true}'},
                    }
                ],
                "usage": {"total_tokens": 2},
            },
        )

    adapter = OpenAICompatibleAdapter(httpx.MockTransport(handler))
    with pytest.raises(DomainError, match="模型输出被截断"):
        adapter.structure(
            ModelConfiguration("http://localhost/v1", "http://localhost/v1/models", "qwen", "test"),
            system_prompt="test",
            source_text="test",
            json_schema={"type": "object"},
        )
    assert requests[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert len(requests) == 1
    assert requests[0]["max_tokens"] == 4096
