"""Unit tests for settings loading and validation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.settings import DEFAULT_DATABASE_URL, Settings

ROOT = Path(__file__).resolve().parents[2]


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DATABASE_URL",
        "LOG_LEVEL",
        "SOURCES_CONFIG_PATH",
        "EXTRACT_MIN_CHARS",
        "EXTRACT_TIMEOUT_SECONDS",
        "EXTRACT_SITE_DELAY_SECONDS",
        "FILTERS_CONFIG_PATH",
        "NVIDIA_API_KEY",
        "NVIDIA_BASE_URL",
        "NVIDIA_SCORING_MODEL",
        "NVIDIA_WRITING_MODEL",
        "NVIDIA_EMBEDDING_MODEL",
        "NVIDIA_TIMEOUT_SECONDS",
        "NVIDIA_MAX_TOKENS",
        "AI_DAILY_SPEND_LIMIT_USD",
        "NVIDIA_INPUT_PRICE_PER_MILLION_USD",
        "NVIDIA_OUTPUT_PRICE_PER_MILLION_USD",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    settings = Settings(_env_file=None)
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.log_level == "INFO"
    assert settings.sources_config_path == Path("config/sources.yaml")
    assert settings.extract_min_chars == 500
    assert settings.extract_timeout_seconds == 20.0
    assert settings.extract_site_delay_seconds == 2.0
    assert settings.filters_config_path == Path("config/filters.yaml")
    assert settings.nvidia_api_key is None
    assert settings.nvidia_base_url == "https://integrate.api.nvidia.com/v1"
    assert settings.nvidia_scoring_model == "qwen/qwen4-35b-a3b"
    assert settings.nvidia_writing_model == "qwen/qwen4-35b-a3b"
    assert settings.nvidia_embedding_model == "nvidia/nemotron-3.5-embed-1b"
    assert settings.nvidia_timeout_seconds == 60.0
    assert settings.nvidia_max_tokens == 1024
    assert settings.ai_daily_spend_limit_usd == Decimal("1.00")
    assert settings.nvidia_input_price_per_million_usd == Decimal("0.20")
    assert settings.nvidia_output_price_per_million_usd == Decimal("0.60")


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/other")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("SOURCES_CONFIG_PATH", "custom/sources.yaml")
    monkeypatch.setenv("EXTRACT_MIN_CHARS", "800")
    monkeypatch.setenv("EXTRACT_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("EXTRACT_SITE_DELAY_SECONDS", "0")
    monkeypatch.setenv("FILTERS_CONFIG_PATH", "custom/filters.yaml")
    monkeypatch.setenv("NVIDIA_API_KEY", "  secret-key  ")
    monkeypatch.setenv("NVIDIA_BASE_URL", "http://localhost:8000/v1/")
    monkeypatch.setenv("NVIDIA_SCORING_MODEL", "custom/score")
    monkeypatch.setenv("NVIDIA_WRITING_MODEL", "custom/write")
    monkeypatch.setenv("NVIDIA_EMBEDDING_MODEL", "custom/embed")
    monkeypatch.setenv("NVIDIA_TIMEOUT_SECONDS", "15")
    monkeypatch.setenv("NVIDIA_MAX_TOKENS", "256")
    monkeypatch.setenv("AI_DAILY_SPEND_LIMIT_USD", "2.50")
    monkeypatch.setenv("NVIDIA_INPUT_PRICE_PER_MILLION_USD", "1.25")
    monkeypatch.setenv("NVIDIA_OUTPUT_PRICE_PER_MILLION_USD", "3.75")
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql+psycopg://u:p@db:5432/other"
    assert settings.log_level == "DEBUG"
    assert settings.sources_config_path == Path("custom/sources.yaml")
    assert settings.extract_min_chars == 800
    assert settings.extract_timeout_seconds == 12.5
    assert settings.extract_site_delay_seconds == 0.0
    assert settings.filters_config_path == Path("custom/filters.yaml")
    assert settings.nvidia_api_key == "secret-key"
    assert settings.nvidia_base_url == "http://localhost:8000/v1"
    assert settings.nvidia_scoring_model == "custom/score"
    assert settings.nvidia_writing_model == "custom/write"
    assert settings.nvidia_embedding_model == "custom/embed"
    assert settings.nvidia_timeout_seconds == 15.0
    assert settings.nvidia_max_tokens == 256
    assert settings.ai_daily_spend_limit_usd == Decimal("2.50")
    assert settings.nvidia_input_price_per_million_usd == Decimal("1.25")
    assert settings.nvidia_output_price_per_million_usd == Decimal("3.75")


def test_blank_nvidia_api_key_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("NVIDIA_API_KEY", "   ")
    assert Settings(_env_file=None).nvidia_api_key is None


@pytest.mark.parametrize(
    "name,value",
    [
        ("EXTRACT_MIN_CHARS", "0"),
        ("EXTRACT_TIMEOUT_SECONDS", "0"),
        ("EXTRACT_SITE_DELAY_SECONDS", "-1"),
        ("NVIDIA_TIMEOUT_SECONDS", "0"),
        ("NVIDIA_MAX_TOKENS", "0"),
        ("NVIDIA_BASE_URL", "ftp://example.test"),
        ("NVIDIA_SCORING_MODEL", "  "),
        ("NVIDIA_WRITING_MODEL", ""),
        ("NVIDIA_EMBEDDING_MODEL", ""),
        ("FILTERS_CONFIG_PATH", "  "),
        ("AI_DAILY_SPEND_LIMIT_USD", "-0.01"),
        ("NVIDIA_INPUT_PRICE_PER_MILLION_USD", "-1"),
        ("NVIDIA_OUTPUT_PRICE_PER_MILLION_USD", "not-a-number"),
    ],
)
def test_invalid_extraction_settings_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("level", ["INFO", "debug", "Warning", "ERROR", "CRITICAL"])
def test_valid_log_levels(monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", level)
    assert Settings(_env_file=None).log_level == level.upper()


def test_invalid_log_level_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "verbose")
    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings(_env_file=None)


def test_invalid_database_url_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    with pytest.raises(ValidationError, match=r"postgresql\+psycopg"):
        Settings(_env_file=None)


def test_env_example_is_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    settings = Settings(_env_file=ROOT / ".env.example")
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.log_level == "INFO"
    assert settings.sources_config_path == Path("config/sources.yaml")
    assert settings.filters_config_path == Path("config/filters.yaml")
    assert settings.nvidia_api_key is None
    assert settings.nvidia_writing_model == "qwen/qwen4-35b-a3b"
    assert settings.ai_daily_spend_limit_usd == Decimal("1.00")
    assert settings.nvidia_input_price_per_million_usd == Decimal("0.20")
    assert settings.nvidia_output_price_per_million_usd == Decimal("0.60")
