"""Application settings, loaded from environment variables and `.env`."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
DEFAULT_DATABASE_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"
DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD = Decimal("1.00")
DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD = Decimal("0.20")
DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD = Decimal("0.60")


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
    # Phase 4 dedupe/relevance thresholds and keywords.
    filters_config_path: Path = Path("config/filters.yaml")
    # NVIDIA hosted API (OpenAI-compatible chat + embeddings); provider is swappable.
    nvidia_api_key: str | None = None
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_scoring_model: str = "qwen/qwen4-35b-a3b"
    nvidia_writing_model: str = "qwen/qwen4-35b-a3b"
    nvidia_embedding_model: str = "nvidia/nemotron-3.5-embed-1b"
    nvidia_timeout_seconds: float = Field(default=60.0, gt=0)
    nvidia_max_tokens: int = Field(default=1024, gt=0)
    # Phase 5 Persian writing daily spend cap (estimated from recorded token use).
    ai_daily_spend_limit_usd: Decimal = Field(default=DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD, ge=0)
    nvidia_input_price_per_million_usd: Decimal = Field(
        default=DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD, ge=0
    )
    nvidia_output_price_per_million_usd: Decimal = Field(
        default=DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD, ge=0
    )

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

    @field_validator("filters_config_path")
    @classmethod
    def _check_filters_config_path(cls, value: Path) -> Path:
        if not str(value).strip():
            raise ValueError("FILTERS_CONFIG_PATH must not be empty")
        return value

    @field_validator("nvidia_api_key")
    @classmethod
    def _check_nvidia_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("nvidia_base_url")
    @classmethod
    def _check_nvidia_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("NVIDIA_BASE_URL must start with http:// or https://")
        return cleaned

    @field_validator("nvidia_scoring_model", "nvidia_writing_model", "nvidia_embedding_model")
    @classmethod
    def _check_nvidia_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("NVIDIA model names must not be empty")
        return cleaned
