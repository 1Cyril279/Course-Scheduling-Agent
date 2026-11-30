from __future__ import annotations

from io import BytesIO

import pytest
from fastapi import UploadFile

from backend.api.uploads import read_upload_limited
from backend.shared.errors import DomainError


@pytest.mark.asyncio
async def test_upload_hard_limit_stops_incremental_read() -> None:
    upload = UploadFile(
        filename="oversized.xlsx",
        file=BytesIO(b"x" * (2 * 1024 * 1024)),
    )

    with pytest.raises(DomainError) as raised:
        await read_upload_limited(
            upload,
            max_bytes=1024 * 1024,
            code="import.file_size",
            title="文件过大",
        )

    assert raised.value.status == 413
    assert raised.value.code == "import.file_size"
