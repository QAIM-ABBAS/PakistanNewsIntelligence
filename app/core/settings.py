"""Application settings, loaded from environment variables and `.env`."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
DEFAULT_DATABASE_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"


class Settings(BaseSettings):
    """Environment-driven settings. See `.env.example` for all variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # SQLAlchemy URL. The psycopg (v3) driver is required.
    database_url: str = DEFAULT_DATABASE_URL
    log_level: str = "INFO"
    # Path to the sources YAML file, relative to the working directory unless absolute.
    sources_config_path: Path = Path("config/sources.yaml")
    # Feed text shorter than this (characters) triggers a page fetch (Phase 3).
    extract_min_chars: int = Field(default=500, gt=0)
    extract_timeout_seconds: float = Field(default=20.0, gt=0)
    extract_site_delay_seconds: float = Field(default=2.0, ge=0)

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value.startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must start with postgresql+psycopg://")
        return value

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in VALID_LOG_LEVELS:
            allowed = ", ".join(sorted(VALID_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of: {allowed}")
        return level

    @field_validator("sources_config_path")
    @classmethod
    def _check_sources_config_path(cls, value: Path) -> Path:
        if not str(value).strip():
            raise ValueError("SOURCES_CONFIG_PATH must not be empty")
        return value
