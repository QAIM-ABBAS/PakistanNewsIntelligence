"""Unit tests for `config/filters.yaml` loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.filters import (
    DEFAULT_FILTERS_CONFIG_PATH,
    DedupeSettings,
    FiltersConfig,
    SelectionSettings,
    default_filters_config,
    load_filters_config,
)

ROOT = Path(__file__).resolve().parents[2]
FILTERS_YAML = ROOT / "config" / "filters.yaml"


def test_project_filters_config_loads_expected_thresholds() -> None:
    config = load_filters_config(FILTERS_YAML)
    assert config.dedupe.window_hours == 72
    assert config.dedupe.title_similarity_threshold == pytest.approx(0.75)
    assert config.dedupe.embedding_similarity_threshold == pytest.approx(0.85)
    assert config.dedupe.embedding_max_chars == 2000
    assert config.selection.min_relevance == 3
    assert config.selection.min_importance == 3
    assert "پاکستان" in config.keywords
    assert "khyber pakhtunkhwa" in config.keywords
    assert default_filters_config() == config
    assert DEFAULT_FILTERS_CONFIG_PATH == FILTERS_YAML


def test_defaults_apply_when_optional_sections_are_omitted(tmp_path: Path) -> None:
    path = tmp_path / "filters.yaml"
    path.write_text("keywords:\n  - pakistan\n", encoding="utf-8")
    config = load_filters_config(path)
    assert config.dedupe == DedupeSettings()
    assert config.selection == SelectionSettings()
    assert config.keywords == ("pakistan",)


def test_keywords_are_cleaned_and_duplicates_rejected(tmp_path: Path) -> None:
    path = tmp_path / "filters.yaml"
    path.write_text("keywords:\n  - '  khyber   pakhtunkhwa '\n  - 'پاکستان'\n", encoding="utf-8")
    assert load_filters_config(path).keywords == ("khyber pakhtunkhwa", "پاکستان")

    path.write_text("keywords:\n  - Pakistan\n  - pakistan\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate keyword"):
        load_filters_config(path)

    path.write_text("keywords:\n  - '   '\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keywords must contain"):
        load_filters_config(path)

    path.write_text("keywords:\n  - '!!!'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keywords must contain"):
        load_filters_config(path)


def test_invalid_filters_files_rejected(tmp_path: Path) -> None:
    path = tmp_path / "filters.yaml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="file is empty"):
        load_filters_config(path)

    path.write_text("keywords: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid YAML"):
        load_filters_config(path)

    path.write_text("dedupe:\n  window_hours: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keywords"):
        load_filters_config(path)

    with pytest.raises(FileNotFoundError):
        load_filters_config(tmp_path / "missing.yaml")


@pytest.mark.parametrize(
    "text",
    [
        "keywords: [pakistan]\ndedupe:\n  window_hours: 0\n",
        "keywords: [pakistan]\ndedupe:\n  title_similarity_threshold: 0\n",
        "keywords: [pakistan]\ndedupe:\n  title_similarity_threshold: 1.5\n",
        "keywords: [pakistan]\ndedupe:\n  embedding_similarity_threshold: 2\n",
        "keywords: [pakistan]\ndedupe:\n  embedding_max_chars: 0\n",
        "keywords: [pakistan]\nselection:\n  min_relevance: 0\n",
        "keywords: [pakistan]\nselection:\n  min_importance: 6\n",
        "keywords: [pakistan]\nunknown: true\n",
    ],
)
def test_out_of_range_or_unknown_filters_rejected(tmp_path: Path, text: str) -> None:
    path = tmp_path / "filters.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="invalid filters config"):
        load_filters_config(path)


def test_filters_config_is_frozen() -> None:
    config = load_filters_config(FILTERS_YAML)
    with pytest.raises(ValidationError):
        config.selection.min_importance = 5  # type: ignore[misc]
    assert isinstance(config, FiltersConfig)
