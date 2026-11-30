from __future__ import annotations

import os
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

TEST_ROOT = Path(tempfile.mkdtemp(prefix="scheduler-test-"))
TEST_DATABASE = TEST_ROOT / "test.db"
os.environ["LOCAL_STORAGE_ROOT"] = str(TEST_ROOT / "storage")
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DATABASE}"
os.environ["APP_ENV"] = "test"
os.environ["OBJECT_STORAGE_DRIVER"] = "local"
os.environ["USE_CELERY"] = "false"
os.environ["SEED_DEMO"] = "true"
os.environ["COOKIE_SECURE"] = "false"

from backend.api.app import app  # noqa: E402


@pytest.fixture(scope="session")
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def authenticated_client(client: TestClient) -> tuple[TestClient, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert response.status_code == 200, response.text
    return client, response.json()["csrf_token"]


def write_headers(
    csrf_token: str,
    *,
    idempotency_key: str | None = None,
    confirm_pending: bool = False,
) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf_token}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    if confirm_pending:
        headers["X-Confirm-Pending"] = "true"
    return headers
