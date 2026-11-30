from __future__ import annotations

from fastapi import UploadFile

from backend.shared.errors import DomainError

UPLOAD_CHUNK_BYTES = 1024 * 1024


async def read_upload_limited(
    upload: UploadFile,
    *,
    max_bytes: int,
    code: str,
    title: str,
) -> bytes:
    """Read an upload incrementally and stop as soon as its hard limit is exceeded."""
    content = bytearray()
    while True:
        chunk = await upload.read(UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        if len(content) + len(chunk) > max_bytes:
            raise DomainError(code, title, status=413)
        content.extend(chunk)
    return bytes(content)
