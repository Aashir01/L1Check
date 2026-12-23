"""Settings, read from the environment (prefix L1CHECK_) or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="L1CHECK_", env_file=".env", extra="ignore")

    env: Literal["development", "production"] = "development"
    data_dir: Path = Path("data")
    database_url: str = ""
    base_url: str = "http://localhost:8000"
    log_level: str = "INFO"

    # Sign-up. With registration closed, accounts are made with `l1check create-user` or by a workspace owner.
    allow_registration: bool = True
    session_days: int = 14
    login_attempts: int = 8
    login_window_minutes: int = 15
    # Number of reverse proxies in front of the app whose X-Forwarded-For can be believed.
    trusted_proxies: int = 0

    # Files are kept in data_dir, or in a bucket when web and worker run on more than one machine.
    s3_bucket: str = ""
    s3_endpoint: str = ""  # for services other than Amazon's

    # Cases a workspace may examine each month. 0 means no limit. `l1check set-limit` changes it for one workspace.
    monthly_cases: int = Field(default=0, ge=0)

    max_upload_mb: int = 20
    max_pages: int = 100
    max_files_per_case: int = 60

    # Extraction with Claude. Both must be set. Without them the offline label reader is used.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = ""
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_max_tokens: int = 32000
    llm_timeout_seconds: float = 300
    # Lets the API hand a declined request to another model. Turn off for models without this feature.
    llm_fallbacks: bool = True

    worker: Literal["inline", "external"] = "inline"
    worker_threads: int = 2
    worker_poll_seconds: float = 1.0
    job_timeout_seconds: int = 900
    job_max_attempts: int = 3

    @field_validator("base_url")
    @classmethod
    def _no_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @model_validator(mode="after")
    def _defaults(self) -> Settings:
        if not self.database_url:
            self.database_url = f"sqlite:///{(self.data_dir / 'l1check.db').as_posix()}"
        if self.anthropic_api_key and self.anthropic_api_key.get_secret_value() and not self.llm_model:
            raise ValueError("L1CHECK_ANTHROPIC_API_KEY is set, so L1CHECK_LLM_MODEL must name the Claude model to use")
        if self.env == "production" and not self.base_url.startswith("https://"):
            raise ValueError(
                "L1CHECK_BASE_URL must start with https:// in production, or session cookies would not be secure"
            )
        return self

    @property
    def llm_enabled(self) -> bool:
        return bool(self.anthropic_api_key and self.anthropic_api_key.get_secret_value() and self.llm_model)

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
