from __future__ import annotations

from collections.abc import Callable

import httpx

from backend.modules.ai_intake.adapters.anthropic_messages import AnthropicMessagesAdapter
from backend.modules.ai_intake.adapters.gemini_generate_content import (
    GeminiGenerateContentAdapter,
)
from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
from backend.modules.ai_intake.adapters.openai_responses import OpenAIResponsesAdapter
from backend.modules.ai_intake.domain import AIProtocol
from backend.modules.ai_intake.ports import LanguageModelPort
from backend.shared.errors import DomainError


def adapter_for_protocol(
    protocol: AIProtocol | str,
    transport: httpx.BaseTransport | None = None,
) -> LanguageModelPort:
    try:
        selected_protocol = AIProtocol(protocol)
    except ValueError as exc:
        raise DomainError(
            "ai.protocol_unsupported",
            "不支持的 AI 接入协议",
            status=422,
            detail=str(protocol),
        ) from exc

    adapters: dict[
        AIProtocol,
        Callable[[httpx.BaseTransport | None], LanguageModelPort],
    ] = {
        AIProtocol.OPENAI_CHAT: OpenAICompatibleAdapter,
        AIProtocol.OPENAI_RESPONSES: OpenAIResponsesAdapter,
        AIProtocol.ANTHROPIC_MESSAGES: AnthropicMessagesAdapter,
        AIProtocol.GEMINI_GENERATE_CONTENT: GeminiGenerateContentAdapter,
    }
    return adapters[selected_protocol](transport)
