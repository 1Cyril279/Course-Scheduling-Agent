from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class DomainError(Exception):
    code: str
    title: str
    status: int = 400
    detail: str | None = None
    field_errors: dict[str, list[str]] = field(default_factory=dict)
    related_entities: list[dict[str, Any]] = field(default_factory=list)
    remediation_links: list[dict[str, str]] = field(default_factory=list)

    def __str__(self) -> str:
        return self.detail or self.title

