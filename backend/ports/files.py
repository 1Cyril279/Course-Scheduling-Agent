from __future__ import annotations

from abc import ABC, abstractmethod


class FileStoragePort(ABC):
    @abstractmethod
    def put(self, path: str, content: bytes, content_type: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def get(self, path: str) -> bytes:
        raise NotImplementedError

