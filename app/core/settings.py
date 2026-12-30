"""Application settings, loaded from environment variables and `.env`."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.embedding import EmbedProvider
from app.core.publishing import PublishingMode

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
DEFAULT_DATABASE_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"
DEFAULT_COLLECTION_MAX_AGE_HOURS = 12.0
DEFAULT_TELEGRAM_API_BASE_URL = "https://api.telegram.org"
DEFAULT_JINA_BASE_URL = "https://api.jina.ai/v1"
DEFAULT_JINA_EMBEDDING_MODEL = "jina-embeddings-v5.1-omni-small"
DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD = Decimal("1.00")
DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD = Decimal("0.20")
DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD = Decimal("0.60")
DEFAULT_ALERT_COOLDOWN_SECONDS = 21600.0
DEFAULT_ALERT_SOURCE_SILENT_SECONDS = 7200.0
DEFAULT_ALERT_ITEMS_FAILING_WINDOW_SECONDS = 3600.0
DEFAULT_ALERT_ITEMS_FAILING_THRESHOLD = 1
DEFAULT_ALERT_QUEUE_MAX_ITEMS = 50
DEFAULT_ALERT_QUEUE_MAX_AGE_SECONDS = 86400.0


def _parse_telegram_user_ids(value: object, env_name: str) -> list[int]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        parts = [part.strip() for part in raw.split(",")]
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = list(value)
    else:
        raise ValueError(f"{env_name} must be a comma-separated list of user IDs")
    user_ids: list[int] = []
    for part in parts:
        if isinstance(part, bool):
            raise ValueError(f"{env_name} must contain positive integer user IDs")
        if isinstance(part, int):
            number = part
        elif isinstance(part, str) and part.isdigit():
            number = int(part)
        else:
            raise ValueError(f"{env_name} must contain positive integer user IDs")
        if number <= 0:
            raise ValueError(f"{env_name} must contain positive integer user IDs")
        if number not in user_ids:
            user_ids.append(number)
    return user_ids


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
    # Skip fetched items whose published_at (or fetched_at when undated) is older than this.
    collection_max_age_hours: float = Field(default=DEFAULT_COLLECTION_MAX_AGE_HOURS, gt=0)
    # Feed text shorter than this (characters) triggers a page fetch (Phase 3).
    extract_min_chars: int = Field(default=500, gt=0)
    extract_timeout_seconds: float = Field(default=20.0, gt=0)
    extract_site_delay_seconds: float = Field(default=2.0, ge=0)
    # Phase 4 dedupe/relevance thresholds and keywords.
    filters_config_path: Path = Path("config/filters.yaml")
    # Embedding backend used by dedupe: Jina AI by default, NVIDIA kept behind the flag.
    embed_provider: EmbedProvider = EmbedProvider.JINA
    # NVIDIA hosted API (OpenAI-compatible chat + optional embeddings); provider is swappable.
    nvidia_api_key: str | None = None
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_scoring_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nvidia_writing_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    nvidia_embedding_model: str = "nvidia/nemotron-3.5-embed-1b"
    nvidia_timeout_seconds: float = Field(default=60.0, gt=0)
    nvidia_max_tokens: int = Field(default=1024, gt=0)
    # Jina AI embeddings for dedupe (active when EMBED_PROVIDER=jina).
    jina_api_key: str | None = None
    jina_base_url: str = DEFAULT_JINA_BASE_URL
    jina_embedding_model: str = DEFAULT_JINA_EMBEDDING_MODEL
    jina_timeout_seconds: float = Field(default=60.0, gt=0)
    # Phase 5 Persian writing daily spend cap (estimated from recorded token use).
    ai_daily_spend_limit_usd: Decimal = Field(default=DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD, ge=0)
    nvidia_input_price_per_million_usd: Decimal = Field(
        default=DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD, ge=0
    )
    nvidia_output_price_per_million_usd: Decimal = Field(
        default=DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD, ge=0
    )
    # Phase 6 Telegram approval/publishing. Secrets stay in `.env` only.
    publishing_mode: PublishingMode = PublishingMode.APPROVAL
    telegram_bot_token: str | None = None
    # Phase M2 manager bot: separate process and token; access is owners from `.env` only.
    manager_bot_token: str | None = None
    telegram_channel_id: str | None = None
    telegram_approver_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    # Owner IDs from `.env`: seeded once and used by the manager bot for access.
    # Falls back to approver IDs only when empty; never editable from chat.
    telegram_owner_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    telegram_api_base_url: str = DEFAULT_TELEGRAM_API_BASE_URL
    telegram_timeout_seconds: float = Field(default=30.0, gt=0)
    # Phase 7 admin alerts (Telegram). Empty admin IDs fall back to approver IDs in the bot.
    telegram_admin_chat_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    telegram_alert_cooldown_seconds: float = Field(default=DEFAULT_ALERT_COOLDOWN_SECONDS, gt=0)
    alert_source_silent_seconds: float = Field(default=DEFAULT_ALERT_SOURCE_SILENT_SECONDS, gt=0)
    alert_items_failing_window_seconds: float = Field(
        default=DEFAULT_ALERT_ITEMS_FAILING_WINDOW_SECONDS, gt=0
    )
    alert_items_failing_threshold: int = Field(default=DEFAULT_ALERT_ITEMS_FAILING_THRESHOLD, gt=0)
    alert_queue_max_items: int = Field(default=DEFAULT_ALERT_QUEUE_MAX_ITEMS, gt=0)
    alert_queue_max_age_seconds: float = Field(default=DEFAULT_ALERT_QUEUE_MAX_AGE_SECONDS, gt=0)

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

    @field_validator("embed_provider", mode="before")
    @classmethod
    def _check_embed_provider(cls, value: object) -> object:
        if isinstance(value, EmbedProvider):
            return value
        cleaned = str(value).strip().lower()
        try:
            return EmbedProvider(cleaned)
        except ValueError:
            raise ValueError("EMBED_PROVIDER must be 'jina' or 'nvidia'") from None

    @field_validator("jina_api_key")
    @classmethod
    def _check_jina_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("jina_base_url")
    @classmethod
    def _check_jina_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("JINA_BASE_URL must start with http:// or https://")
        return cleaned

    @field_validator("jina_embedding_model")
    @classmethod
    def _check_jina_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Jina model name must not be empty")
        return cleaned

    @field_validator("publishing_mode", mode="before")
    @classmethod
    def _check_publishing_mode(cls, value: object) -> object:
        if isinstance(value, PublishingMode):
            return value
        cleaned = str(value).strip().lower()
        try:
            return PublishingMode(cleaned)
        except ValueError:
            raise ValueError("PUBLISHING_MODE must be 'approval' or 'auto'") from None

    @field_validator("telegram_bot_token", "manager_bot_token")
    @classmethod
    def _check_telegram_bot_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("telegram_channel_id")
    @classmethod
    def _check_telegram_channel_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("telegram_approver_ids", mode="before")
    @classmethod
    def _check_telegram_approver_ids(cls, value: object) -> list[int]:
        return _parse_telegram_user_ids(value, "TELEGRAM_APPROVER_IDS")

    @field_validator("telegram_owner_ids", mode="before")
    @classmethod
    def _check_telegram_owner_ids(cls, value: object) -> list[int]:
        return _parse_telegram_user_ids(value, "TELEGRAM_OWNER_IDS")

    @field_validator("telegram_api_base_url")
    @classmethod
    def _check_telegram_api_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("TELEGRAM_API_BASE_URL must start with http:// or https://")
        return cleaned

    @field_validator("telegram_admin_chat_ids", mode="before")
    @classmethod
    def _check_telegram_admin_chat_ids(cls, value: object) -> list[int]:
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            parts = [part.strip() for part in raw.split(",")]
        elif isinstance(value, (list, tuple, set, frozenset)):
            parts = list(value)
        else:
            raise ValueError("TELEGRAM_ADMIN_CHAT_IDS must be a comma-separated list of chat IDs")
        chat_ids: list[int] = []
        for part in parts:
            if isinstance(part, bool):
                raise ValueError("TELEGRAM_ADMIN_CHAT_IDS must contain non-zero integer chat IDs")
            if isinstance(part, int):
                number = part
            elif isinstance(part, str) and part.lstrip("-").isdigit() and part.count("-") <= 1:
                number = int(part)
            else:
                raise ValueError("TELEGRAM_ADMIN_CHAT_IDS must contain non-zero integer chat IDs")
            if number == 0:
                raise ValueError("TELEGRAM_ADMIN_CHAT_IDS must contain non-zero integer chat IDs")
            if number not in chat_ids:
                chat_ids.append(number)
        return chat_ids

    def effective_owner_ids(self) -> tuple[int, ...]:
        """Owner IDs from `.env`; falls back to approver IDs only when unset."""
        owners = tuple(self.telegram_owner_ids)
        return owners if owners else tuple(self.telegram_approver_ids)
