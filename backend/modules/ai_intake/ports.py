from __future__ import annotations

from typing import Any, Protocol

from backend.modules.ai_intake.domain import (
    DiscoveredModel,
    ExtractedDocument,
    ExtractedSegment,
    ModelConfiguration,
    StructuredModelResult,
)


class LanguageModelPort(Protocol):
    def discover_models(self, config: ModelConfiguration) -> list[DiscoveredModel]: ...

    def test_connection(self, config: ModelConfiguration) -> dict[str, Any]: ...

    def structure(
        self,
        config: ModelConfiguration,
        *,
        system_prompt: str,
        source_text: str,
        json_schema: dict[str, Any],
    ) -> StructuredModelResult: ...


class OcrPort(Protocol):
    def extract(self, content: bytes, filename: str) -> list[ExtractedSegment]: ...


class DocumentExtractorPort(Protocol):
    def extract(
        self,
        content: bytes,
        filename: str,
        media_type: str,
    ) -> ExtractedDocument: ...


class SecretCipherPort(Protocol):
    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class ConversionArtifactPort(Protocol):
    def put(self, path: str, content: bytes, content_type: str) -> str: ...

    def get(self, path: str) -> bytes: ...

