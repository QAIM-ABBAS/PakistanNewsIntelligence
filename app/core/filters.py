"""Loading and validating `config/filters.yaml` (Phase 4 thresholds and keywords)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DEFAULT_FILTERS_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "filters.yaml"


class DedupeSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window_hours: int = Field(default=72, ge=1)
    title_similarity_threshold: float = Field(default=0.75, gt=0, le=1)
    embedding_similarity_threshold: float = Field(default=0.85, gt=0, le=1)
    embedding_max_chars: int = Field(default=2000, gt=0)


class SelectionSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_relevance: int = Field(default=3, ge=1, le=5)
    min_importance: int = Field(default=3, ge=1, le=5)


class FiltersConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    keywords: tuple[str, ...] = Field(min_length=1)
    dedupe: DedupeSettings = Field(default_factory=DedupeSettings)
    selection: SelectionSettings = Field(default_factory=SelectionSettings)

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for keyword in value:
            normalized = " ".join(keyword.split())
            if not normalized or not any(char.isalnum() for char in normalized):
                raise ValueError("keywords must contain letters or digits")
            folded = normalized.casefold()
            if folded in seen:
                raise ValueError(f"duplicate keyword: {normalized!r}")
            seen.add(folded)
            cleaned.append(normalized)
        return tuple(cleaned)


def load_filters_config(path: str | Path) -> FiltersConfig:
    """Read and validate the filters file. Raises FileNotFoundError or ValueError."""
    config_path = Path(path)
    text = config_path.read_text(encoding="utf-8")
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{config_path}: invalid YAML: {exc}") from exc
    if raw is None:
        raise ValueError(f"{config_path}: file is empty")
    try:
        return FiltersConfig.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"{config_path}: invalid filters config:\n{exc}") from exc


@lru_cache(maxsize=1)
def default_filters_config() -> FiltersConfig:
    """The repository's `config/filters.yaml`, used when a caller passes no settings."""
    return load_filters_config(DEFAULT_FILTERS_CONFIG_PATH)
