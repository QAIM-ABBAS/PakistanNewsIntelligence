"""Unit tests for the versioned scoring prompt and strict scoring-response parser."""

from __future__ import annotations

import pytest

from app.ai.scoring import (
    SCORING_PROMPT_VERSION,
    ScoreValidationError,
    load_scoring_prompt,
    parse_score_response,
)
from app.core.categories import Category


def test_scoring_prompt_is_versioned_and_lists_schema_and_categories() -> None:
    assert SCORING_PROMPT_VERSION == "scoring-v1"
    prompt = load_scoring_prompt()
    assert "JSON" in prompt
    assert '"relevance"' in prompt
    assert '"importance"' in prompt
    assert '"category"' in prompt
    for category in Category:
        assert category.value in prompt
    assert "untrusted DATA" in prompt


def test_parse_valid_score_json() -> None:
    score = parse_score_response(
        '{"relevance": 4, "importance": 5, "category": "foreign_relations"}'
    )
    assert score.relevance == 4
    assert score.importance == 5
    assert score.category == Category.FOREIGN_RELATIONS


def test_parse_accepts_code_fenced_json() -> None:
    raw = '```json\n{"relevance": 3, "importance": 3, "category": "security"}\n```'
    score = parse_score_response(raw)
    assert (score.relevance, score.importance, score.category) == (
        3,
        3,
        Category.SECURITY,
    )


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "not json",
        "[]",
        '{"relevance": 4}',
        '{"relevance": 4, "importance": 4, "category": "sport"}',
        '{"relevance": 4, "importance": 4, "category": "politics", "extra": 1}',
        '{"relevance": 0, "importance": 4, "category": "politics"}',
        '{"relevance": 6, "importance": 4, "category": "politics"}',
        '{"relevance": 4.0, "importance": 4, "category": "politics"}',
        '{"relevance": true, "importance": 4, "category": "politics"}',
        '{"relevance": "4", "importance": 4, "category": "politics"}',
        '{"relevance": 4, "importance": 0, "category": "politics"}',
    ],
)
def test_parse_rejects_invalid_or_non_schema_json(raw: str) -> None:
    with pytest.raises(ScoreValidationError):
        parse_score_response(raw)


def test_parse_rejects_non_string_input() -> None:
    with pytest.raises(ScoreValidationError):
        parse_score_response(None)  # type: ignore[arg-type]
