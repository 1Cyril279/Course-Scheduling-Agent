from uuid import uuid4

import pytest

from tests.conftest import write_headers


@pytest.fixture
def term_admin(client):
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert login.status_code == 200
    return client, login.json()["csrf_token"]


@pytest.mark.parametrize(
    "changes",
    [
        {"academic_year": " "},
        {"semester": ""},
        {"academic_year": "x" * 33},
        {"teaching_days": []},
        {"teaching_days": [0, 0]},
        {"teaching_days": [-1]},
        {"teaching_days": [7]},
        {"teaching_days": [True]},
        {"teaching_days": ["0"]},
        {"ends_on": "2026-08-01"},
    ],
)
def test_term_setup_rejects_invalid_data(term_admin, changes):
    client, csrf = term_admin
    response = client.post(
        "/api/v1/terms",
        headers=write_headers(csrf),
        json={
            "academic_year": f"audit-{uuid4().hex[:8]}",
            "semester": "秋季",
            "starts_on": "2026-09-01",
            "ends_on": "2027-01-31",
            **changes,
        },
    )
    assert response.status_code == 422, response.text


def test_term_setup_creates_selectable_term_without_csrf_bypass(term_admin):
    client, csrf = term_admin
    payload = {
        "academic_year": f"audit-{uuid4().hex[:8]}",
        "semester": "秋季",
        "starts_on": "2026-09-01",
        "ends_on": "2027-01-31",
        "teaching_days": [0, 2, 4],
    }
    assert client.post("/api/v1/terms", json=payload).status_code == 403
    response = client.post("/api/v1/terms", json=payload, headers=write_headers(csrf))
    assert response.status_code == 200, response.text
    assert response.json()["id"] in {term["id"] for term in client.get("/api/v1/terms").json()}
    assert client.get("/api/v1/me").headers["Cache-Control"] == "no-store"
