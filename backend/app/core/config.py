"""Application configuration (12-factor: everything comes from the environment)."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEV_SECRET = "dev-only-insecure-secret-change-me-0123456789"  # noqa: S105 # nosec B105 — dev default; prod refuses to start with it


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SUPPORTIQ_", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    app_name: str = "SupportIQ"

    # Persistence / infrastructure
    database_url: str = "sqlite:///./supportiq.db"
    redis_url: str | None = None  # None → in-memory queue + rate limiter (single process only)
    run_embedded_worker: bool = True  # dev convenience: consume jobs inside the API process

    # Auth
    jwt_secret: str = _INSECURE_DEV_SECRET
    jwt_issuer: str = "supportiq"
    jwt_audience: str = "supportiq-api"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7

    # HTTP hardening
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:8000"])
    max_request_bytes: int = 64 * 1024
    rate_limit_per_minute: int = 120
    login_rate_limit_per_minute: int = 10

    # LLM
    llm_provider: Literal["fake", "anthropic"] = "fake"
    llm_model: str = "claude-opus-5-5"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2
    breaker_failure_threshold: int = 5
    breaker_reset_seconds: float = 30.0
    retrieval_top_k: int = 4
    retrieval_min_score: float = 0.5

    # Worker
    job_max_attempts: int = 5
    worker_concurrency: int = 4

    @model_validator(mode="after")
    def _refuse_insecure_prod(self) -> Settings:
        if self.env == "prod":
            if self.jwt_secret == _INSECURE_DEV_SECRET or len(self.jwt_secret) < 32:
                raise ValueError("SUPPORTIQ_JWT_SECRET must be set to a strong (>=32 char) secret in prod")
            if self.database_url.startswith("sqlite"):
                raise ValueError("SQLite is not supported in prod; set SUPPORTIQ_DATABASE_URL")
            if self.redis_url is None:
                raise ValueError("SUPPORTIQ_REDIS_URL is required in prod (multi-replica queue + rate limits)")
            if self.run_embedded_worker:
                raise ValueError("Run dedicated worker pods in prod (SUPPORTIQ_RUN_EMBEDDED_WORKER=false)")
        return self

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()
