"""Application configuration loaded exclusively from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for CodeForge."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        populate_by_name=True,
    )

    # Google Gemini AI configuration
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", validation_alias="GEMINI_MODEL")
    gemini_timeout_sec: float = Field(default=60.0, validation_alias="GEMINI_TIMEOUT_SEC", gt=0)
    gemini_max_retries: int = Field(default=3, validation_alias="GEMINI_MAX_RETRIES", ge=0)

    # GitHub configuration
    github_token: SecretStr | None = Field(default=None, validation_alias="GITHUB_TOKEN")

    # Core application configuration
    codeforge_env: str = Field(default="development", validation_alias="CODEFORGE_ENV")
    codeforge_log_level: str = Field(default="INFO", validation_alias="CODEFORGE_LOG_LEVEL")
    codeforge_database_url: str = Field(
        default="sqlite+aiosqlite:///./data/codeforge.db",
        validation_alias="CODEFORGE_DATABASE_URL",
    )
    codeforge_workspace_dir: Path = Field(
        default=Path("./data/workspaces"),
        validation_alias="CODEFORGE_WORKSPACE_DIR",
    )

    # Deterministic Docker evaluation harness settings
    codeforge_docker_image: str = Field(
        default="codeforge-eval-python:3.13-slim",
        validation_alias="CODEFORGE_DOCKER_IMAGE",
    )
    codeforge_eval_timeout_sec: int = Field(
        default=120,
        validation_alias="CODEFORGE_EVAL_TIMEOUT_SEC",
        gt=0,
    )
    codeforge_eval_memory_limit: str = Field(
        default="1g",
        validation_alias="CODEFORGE_EVAL_MEMORY_LIMIT",
    )
    codeforge_eval_cpu_quota: int = Field(
        default=100000,
        validation_alias="CODEFORGE_EVAL_CPU_QUOTA",
        gt=0,
    )
    codeforge_agent_network_mode: Literal["no-network", "public", "allowlist"] | None = Field(
        default=None,
        validation_alias="CODEFORGE_AGENT_NETWORK_MODE",
    )
    codeforge_agent_allowed_hosts: str = Field(
        default="",
        validation_alias="CODEFORGE_AGENT_ALLOWED_HOSTS",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
