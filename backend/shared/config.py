from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    app_secret: str = "development-secret-change-before-production"
    database_url: str = "sqlite:///./scheduler-dev.db"
    redis_url: str = "redis://localhost:6379/0"
    object_storage_endpoint: str = "http://localhost:9000"
    object_storage_access_key: str = "scheduler"
    object_storage_secret_key: str = "replace-me"
    object_storage_bucket: str = "scheduler"
    object_storage_driver: str = "local"
    bootstrap_admin_password: str = "admin123"
    default_school_timezone: str = "Asia/Shanghai"
    web_origin: str = "http://localhost:5173"
    cookie_secure: bool = False
    use_celery: bool = False
    seed_demo: bool = True
    session_hours: int = Field(default=12, ge=1, le=168)
    ai_credential_master_key: str = ""
    local_storage_root: str = "storage"
    local_worker_enabled: bool = True
    local_worker_poll_seconds: float = 2.0
    ai_max_files: int = Field(default=20, ge=1, le=100)
    ai_max_total_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    ai_run_inline: bool = True
    ocr_use_doc_unwarping: bool = False
    ocr_profile: Literal["cpu", "accurate"] = "cpu"
    job_lease_seconds: int = Field(default=120, ge=30)
    job_heartbeat_seconds: int = Field(default=15, ge=1)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    solver_num_workers: int = Field(default=8, ge=1, le=64)

    @model_validator(mode="after")
    def validate_production_safety(self) -> Settings:
        if self.job_heartbeat_seconds * 3 >= self.job_lease_seconds:
            raise ValueError("heartbeat must be less than one third of the lease")
        if not self.is_production:
            return self
        problems: list[str] = []
        if self.seed_demo:
            problems.append("SEED_DEMO must be false")
        if self.bootstrap_admin_password in {"admin123", "change-me-before-production"}:
            problems.append("BOOTSTRAP_ADMIN_PASSWORD must not use a default value")
        if (
            self.app_secret == "development-secret-change-before-production"
            or self.app_secret.startswith("replace-with")
            or len(self.app_secret) < 32
        ):
            problems.append("APP_SECRET must contain at least 32 non-default characters")
        if (
            self.object_storage_access_key == "scheduler"
            or self.object_storage_secret_key in {"replace-me", "scheduler"}
        ):
            problems.append("object storage credentials must not use default values")
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true")
        if not self.ai_credential_master_key or self.ai_credential_master_key.startswith(
            "replace-with-"
        ):
            problems.append("AI_CREDENTIAL_MASTER_KEY must be configured")
        if problems:
            raise ValueError("unsafe production configuration: " + "; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
