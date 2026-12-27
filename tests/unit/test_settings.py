"""Unit tests for settings loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.settings import DEFAULT_DATABASE_URL, Settings

ROOT = Path(__file__).resolve().parents[2]


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "LOG_LEVEL", "SOURCES_CONFIG_PATH"):
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    settings = Settings(_env_file=None)
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.log_level == "INFO"
    assert settings.sources_config_path == Path("config/sources.yaml")


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/other")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("SOURCES_CONFIG_PATH", "custom/sources.yaml")
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql+psycopg://u:p@db:5432/other"
    assert settings.log_level == "DEBUG"
    assert settings.sources_config_path == Path("custom/sources.yaml")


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
