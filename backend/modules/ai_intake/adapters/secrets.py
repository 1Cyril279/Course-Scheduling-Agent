from __future__ import annotations

import base64
import hashlib
import os
from typing import cast

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.shared.config import get_settings
from backend.shared.errors import DomainError


class AesGcmSecretCipher:
    """Versioned authenticated encryption for provider credentials."""

    VERSION = "v1"

    def __init__(self, master_key: str | None = None) -> None:
        settings = get_settings()
        configured = master_key or settings.ai_credential_master_key
        if not configured:
            if settings.is_production:
                raise RuntimeError("AI_CREDENTIAL_MASTER_KEY must be set in production")
            configured = settings.app_secret
        try:
            decoded = base64.urlsafe_b64decode(configured + "=" * (-len(configured) % 4))
        except ValueError:
            decoded = b""
        self._key = (
            decoded
            if len(decoded) == 32
            else hashlib.sha256(configured.encode("utf-8")).digest()
        )

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        nonce = os.urandom(12)
        encrypted = AESGCM(self._key).encrypt(
            nonce, plaintext.encode("utf-8"), self.VERSION.encode("ascii")
        )
        return ":".join(
            (
                self.VERSION,
                base64.urlsafe_b64encode(nonce).decode("ascii"),
                base64.urlsafe_b64encode(encrypted).decode("ascii"),
            )
        )

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            version, nonce_text, encrypted_text = ciphertext.split(":", 2)
            if version != self.VERSION:
                raise ValueError("unsupported version")
            plaintext = cast(
                bytes,
                AESGCM(self._key).decrypt(
                    base64.urlsafe_b64decode(nonce_text),
                    base64.urlsafe_b64decode(encrypted_text),
                    version.encode("ascii"),
                ),
            )
            return plaintext.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise DomainError(
                "ai.secret_invalid",
                "AI 服务密钥无法解密",
                status=500,
            ) from exc
