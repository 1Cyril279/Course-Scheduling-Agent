from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api.security import verify_password
from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import AccountRole, School, User
from scripts.bootstrap_school import bootstrap
from scripts.production_preflight import validate


def test_bootstrap_is_idempotent_and_conflicts_rollback(client: TestClient) -> None:
    school_id = str(uuid4())
    with SessionLocal.begin() as db:
        assert bootstrap(db, school_id, "生产初始化探针", "first-admin", "initial-random-pass123")
    with SessionLocal.begin() as db:
        assert not bootstrap(db, school_id, "生产初始化探针", "first-admin", "new-password-ignored")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.school_id == school_id))
        assert user.must_change_password and verify_password(
            user.password_hash, "initial-random-pass123"
        )
        assert (
            len(list(db.scalars(select(AccountRole).where(AccountRole.school_id == school_id))))
            == 4
        )
    with pytest.raises(ValueError, match="名称不同"), SessionLocal.begin() as db:
        bootstrap(db, school_id, "错误学校", "first-admin", "initial-random-pass123")
    with SessionLocal() as db:
        assert db.get(School, school_id).name == "生产初始化探针"
    from backend.api.app import app

    client = TestClient(app)
    login = client.post(
        "/api/v1/auth/login",
        json={
            "school_id": school_id,
            "username": "first-admin",
            "password": "initial-random-pass123",
        },
    )
    assert login.status_code == 200 and login.json()["must_change_password"]
    assert client.get("/api/v1/terms").status_code == 403
    client.close()


def test_production_preflight_rejects_placeholders() -> None:
    with pytest.raises(ValueError, match="POSTGRES_ADMIN_PASSWORD"):
        validate({})


def test_readiness_reports_dependency_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "backend.services.readiness.check_dependencies", lambda: {"database": False, "queue": True}
    )
    assert client.get("/api/health").status_code == 200
    result = client.get("/api/ready")
    assert result.status_code == 503 and result.json()["checks"]["database"] is False


def test_preflight_checks_real_certificate_and_file_permissions(tmp_path) -> None:
    import secrets
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from scripts.production_preflight import SECRETS, read_env

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "schedule.example.edu")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("schedule.example.edu")]), False)
        .sign(key, hashes.SHA256())
    )
    (tmp_path / "fullchain.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = tmp_path / "privkey.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private.chmod(0o600)
    values = {name: secrets.token_urlsafe(32) for name in SECRETS}
    values.update(
        SERVER_NAME="schedule.example.edu",
        TLS_DIR=str(tmp_path),
        OBJECT_STORAGE_ACCESS_KEY="isolated-storage-user",
    )
    for name in ("POSTGRES_IMAGE", "REDIS_IMAGE", "MINIO_IMAGE"):
        values[name] = "probe/image@sha256:" + "a" * 64
    env = tmp_path / "production.env"
    env.write_text("".join(f"{name}={value}\n" for name, value in values.items()))
    env.chmod(0o600)
    validate(read_env(env))
    with pytest.raises(ValueError, match="不覆盖"):
        validate({**values, "SERVER_NAME": "other.example.edu"})
    private.chmod(0o644)
    with pytest.raises(ValueError, match="TLS私钥"):
        validate(values)
    env.chmod(0o644)
    with pytest.raises(ValueError, match="环境文件"):
        read_env(env)
