"""Validate a production env/certificate without printing secrets or changing services."""

from __future__ import annotations

import argparse
import re
import stat
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization

SECRETS = (
    "POSTGRES_ADMIN_PASSWORD",
    "MIGRATOR_DB_PASSWORD",
    "APP_DB_PASSWORD",
    "REDIS_PASSWORD",
    "APP_SECRET",
    "AI_CREDENTIAL_MASTER_KEY",
    "BOOTSTRAP_ADMIN_PASSWORD",
    "OBJECT_STORAGE_SECRET_KEY",
)


def read_env(path: Path) -> dict[str, str]:
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("生产环境文件必须使用 chmod 600")
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, separator, value = line.partition("=")
            if not separator or not re.fullmatch(r"[A-Z][A-Z_0-9]*", key):
                raise ValueError("环境文件格式错误；仅支持 KEY=value")
            if key in values:
                raise ValueError(f"环境变量重复: {key}")
            values[key] = value
    return values


def validate(values: dict[str, str]) -> None:
    for name in SECRETS:
        value = values.get(name, "")
        if (
            len(value) < 32
            or value.startswith("replace-")
            or not re.fullmatch(r"[A-Za-z0-9_-]+", value)
        ):
            raise ValueError(f"{name} 必须为至少32字符的独立URL安全随机值")
    if len({values[name] for name in SECRETS}) != len(SECRETS):
        raise ValueError("各服务密钥不能重复使用")
    for name in ("POSTGRES_IMAGE", "REDIS_IMAGE", "MINIO_IMAGE"):
        if not re.fullmatch(r"[\w./:-]+@sha256:[a-f0-9]{64}", values.get(name, "")):
            raise ValueError(f"{name} 必须指定镜像sha256摘要")
    name = values.get("SERVER_NAME", "")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", name) or name in {
        "localhost",
        "scheduler.school.internal",
    }:
        raise ValueError("SERVER_NAME 必须填写学校实际域名")
    access = values.get("OBJECT_STORAGE_ACCESS_KEY", "")
    if len(access) < 8 or access.startswith("replace-") or access == "scheduler":
        raise ValueError("对象存储账号不可使用占位值")
    directory = Path(values["TLS_DIR"])
    if not directory.is_absolute():
        raise ValueError("TLS_DIR 必须为绝对路径")
    cert = x509.load_pem_x509_certificate((directory / "fullchain.pem").read_bytes())
    key_path = directory / "privkey.pem"
    if stat.S_IMODE(key_path.stat().st_mode) & 0o077:
        raise ValueError("TLS私钥权限必须为600")
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)

    def public_bytes(public: object) -> bytes:
        return public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    if public_bytes(cert.public_key()) != public_bytes(key.public_key()):
        raise ValueError("证书与私钥不匹配")
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
        raise ValueError("TLS证书尚未生效或已过期")
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns = names.get_values_for_type(x509.DNSName)
    if name not in dns and "*." + name.partition(".")[2] not in dns:
        raise ValueError("TLS证书不覆盖学校域名")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, required=True)
    args = parser.parse_args()
    try:
        validate(read_env(args.env))
    except (ValueError, KeyError, OSError, x509.ExtensionNotFound) as error:
        # Validation messages contain names, never environment values.
        raise SystemExit(f"生产预检未通过: {error}") from None
    print("生产环境配置和TLS证书预检通过；尚需容器运行验收")


if __name__ == "__main__":
    main()
