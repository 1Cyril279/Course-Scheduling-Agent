from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ProviderKind(StrEnum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    DEEPSEEK = "deepseek"
    KIMI = "kimi"
    OPENROUTER = "openrouter"
    CUSTOM = "custom"


class AIProtocol(StrEnum):
    OPENAI_CHAT = "openai_chat"
    OPENAI_RESPONSES = "openai_responses"
    ANTHROPIC_MESSAGES = "anthropic_messages"
    GEMINI_GENERATE_CONTENT = "gemini_generate_content"


class ProviderScope(StrEnum):
    SCHOOL = "school"
    PERSONAL = "personal"


class ConversionStatus(StrEnum):
    CREATED = "created"
    EXTRACTING = "extracting"
    AWAITING_CONSENT = "awaiting_consent"
    STRUCTURING = "structuring"
    NEEDS_CLARIFICATION = "needs_clarification"
    VALIDATING = "validating"
    READY_FOR_REVIEW = "ready_for_review"
    IMPORTS_PREPARED = "imports_prepared"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = {
    ConversionStatus.COMPLETED,
    ConversionStatus.FAILED,
    ConversionStatus.CANCELLED,
}


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    kind: ProviderKind
    name: str
    base_url: str
    models_url: str
    website_url: str
    default_headers: dict[str, str] = field(default_factory=dict)
    protocol: AIProtocol = AIProtocol.OPENAI_CHAT


PROVIDER_PRESETS = (
    ProviderPreset(
        ProviderKind.OPENAI,
        "OpenAI",
        "https://api.openai.com/v1",
        "https://api.openai.com/v1/models",
        "https://platform.openai.com",
        protocol=AIProtocol.OPENAI_RESPONSES,
    ),
    ProviderPreset(
        ProviderKind.ANTHROPIC,
        "Anthropic",
        "https://api.anthropic.com/v1",
        "https://api.anthropic.com/v1/models",
        "https://console.anthropic.com",
        protocol=AIProtocol.ANTHROPIC_MESSAGES,
    ),
    ProviderPreset(
        ProviderKind.GEMINI,
        "Gemini",
        "https://generativelanguage.googleapis.com/v1beta",
        "https://generativelanguage.googleapis.com/v1beta/models",
        "https://aistudio.google.com",
        protocol=AIProtocol.GEMINI_GENERATE_CONTENT,
    ),
    ProviderPreset(
        ProviderKind.DEEPSEEK,
        "DeepSeek",
        "https://api.deepseek.com",
        "https://api.deepseek.com/models",
        "https://platform.deepseek.com",
    ),
    ProviderPreset(
        ProviderKind.KIMI,
        "Kimi",
        "https://api.moonshot.cn/v1",
        "https://api.moonshot.cn/v1/models",
        "https://platform.moonshot.cn",
    ),
    ProviderPreset(
        ProviderKind.OPENROUTER,
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/api/v1/models",
        "https://openrouter.ai",
        {
            "HTTP-Referer": "https://scheduler.local",
            "X-Title": "High School Scheduler",
        },
    ),
)


@dataclass(frozen=True, slots=True)
class ModelConfiguration:
    base_url: str
    models_url: str
    model: str
    api_key: str
    timeout_seconds: int = 90
    retry_count: int = 2
    temperature: float = 0.0
    max_output_tokens: int = 4096
    enable_thinking: bool = False
    structured_output: str = "auto"
    vision_support: str = "auto"
    custom_headers: dict[str, str] = field(default_factory=dict)
    proxy_url: str | None = None
    supported_parameters: tuple[str, ...] | None = None
    protocol: AIProtocol = AIProtocol.OPENAI_CHAT


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    id: str
    name: str
    context_length: int | None = None
    supports_structured_output: bool | None = None
    supports_vision: bool | None = None
    supported_parameters: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: float | None = None


@dataclass(frozen=True, slots=True)
class StructuredModelResult:
    payload: dict[str, Any]
    usage: ModelUsage
    provider_request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedSegment:
    source_ref: str
    text: str
    page: int | None = None
    confidence: float = 1.0
    kind: str = "text"


@dataclass(frozen=True, slots=True)
class ExtractedDocument:
    filename: str
    media_type: str
    segments: tuple[ExtractedSegment, ...]
    used_ocr: bool = False

    @property
    def text(self) -> str:
        return "\n\n".join(
            f"[来源:{segment.source_ref}]\n{segment.text}"
            for segment in self.segments
            if segment.text.strip()
        )


ALLOWED_TRANSITIONS: dict[ConversionStatus, set[ConversionStatus]] = {
    ConversionStatus.CREATED: {
        ConversionStatus.EXTRACTING,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.EXTRACTING: {
        ConversionStatus.AWAITING_CONSENT,
        ConversionStatus.STRUCTURING,
        ConversionStatus.FAILED,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.AWAITING_CONSENT: {
        ConversionStatus.STRUCTURING,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.STRUCTURING: {
        ConversionStatus.NEEDS_CLARIFICATION,
        ConversionStatus.VALIDATING,
        ConversionStatus.FAILED,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.NEEDS_CLARIFICATION: {
        ConversionStatus.STRUCTURING,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.VALIDATING: {
        ConversionStatus.READY_FOR_REVIEW,
        ConversionStatus.NEEDS_CLARIFICATION,
        ConversionStatus.FAILED,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.READY_FOR_REVIEW: {
        ConversionStatus.IMPORTS_PREPARED,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.IMPORTS_PREPARED: {
        ConversionStatus.COMPLETED,
        ConversionStatus.CANCELLED,
    },
    ConversionStatus.COMPLETED: set(),
    ConversionStatus.FAILED: set(),
    ConversionStatus.CANCELLED: set(),
}


def can_transition(current: str, target: str) -> bool:
    return ConversionStatus(target) in ALLOWED_TRANSITIONS[ConversionStatus(current)]
