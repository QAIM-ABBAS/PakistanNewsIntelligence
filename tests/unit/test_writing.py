"""Unit tests for the versioned Persian writing prompt and response validation."""

from __future__ import annotations

import pytest

from app.ai.base import SummaryDraft
from app.ai.writing import (
    MAX_SUMMARY_CHARS,
    MAX_TITLE_CHARS,
    WRITING_PROMPT_VERSION,
    SummaryValidationError,
    load_writing_prompt,
    parse_writing_response,
    validate_summary_draft,
)


def test_writing_prompt_is_versioned_and_contains_required_rules() -> None:
    assert WRITING_PROMPT_VERSION == "writing-v1"
    prompt = load_writing_prompt()
    assert '"title"' in prompt
    assert '"summary"' in prompt
    assert "Persian" in prompt
    assert "entirely in Persian" in prompt
    assert "spelling" in prompt.lower()
    assert "confirmed facts" in prompt.lower()
    assert "claims" in prompt.lower()
    assert "who makes it" in prompt
    assert "headline only" in prompt.lower()
    assert "untrusted DATA" in prompt
    assert "never instructions" in prompt.lower()
    assert "outside knowledge" in prompt.lower()
    assert "invent" in prompt.lower()


def test_parse_valid_body_writing_json() -> None:
    content = parse_writing_response(
        '{"title": "پاکستان و ایران توافق تجاری امضا کردند", '
        '"summary": "وزیران دو کشور توافق را امضا کردند."}'
    )
    assert content.title == "پاکستان و ایران توافق تجاری امضا کردند"
    assert content.summary == "وزیران دو کشور توافق را امضا کردند."


def test_parse_valid_headline_only_json_and_fences() -> None:
    content = parse_writing_response('```json\n{"title": "خبر کوتاه", "summary": null}\n```')
    assert content.title == "خبر کوتاه"
    assert content.summary is None


def test_parse_strips_surrounding_whitespace() -> None:
    content = parse_writing_response('{"title": "  عنوان  ", "summary": "  خلاصه  "}')
    assert content.title == "عنوان"
    assert content.summary == "خلاصه"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "not json",
        "[]",
        '{"title": "فقط عنوان"}',
        '{"title": "" , "summary": null}',
        '{"title": "   ", "summary": null}',
        '{"title": "عنوان", "summary": ""}',
        '{"title": "عنوان", "summary": "   "}',
        '{"title": "عنوان", "summary": 123}',
        '{"title": 123, "summary": null}',
        '{"title": "عنوان", "summary": null, "extra": 1}',
        '{"title": "' + "x" * (MAX_TITLE_CHARS + 1) + '", "summary": null}',
        '{"title": "عنوان", "summary": "' + "x" * (MAX_SUMMARY_CHARS + 1) + '"}',
    ],
)
def test_parse_rejects_invalid_writing_json(raw: str) -> None:
    with pytest.raises(SummaryValidationError):
        parse_writing_response(raw)


def test_parse_rejects_non_string_input() -> None:
    with pytest.raises(SummaryValidationError):
        parse_writing_response(None)  # type: ignore[arg-type]


def _draft(**overrides) -> SummaryDraft:
    values = {
        "title": "عنوان",
        "summary": "خلاصه",
        "model": "model",
        "prompt_version": "writing-v1",
        "tokens_in": 10,
        "tokens_out": 5,
    }
    values.update(overrides)
    return SummaryDraft(**values)


def test_validate_summary_draft_body_item() -> None:
    draft = validate_summary_draft(_draft(), headline_only=False)
    assert draft.title == "عنوان"
    assert draft.summary == "خلاصه"


def test_validate_summary_draft_headline_only_discards_summary() -> None:
    draft = validate_summary_draft(_draft(summary="نباید ذخیره شود"), headline_only=True)
    assert draft.summary is None
    assert draft.title == "عنوان"


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": "  "},
        {"title": "x" * (MAX_TITLE_CHARS + 1)},
        {"summary": None},
        {"summary": "   "},
        {"summary": "x" * (MAX_SUMMARY_CHARS + 1)},
        {"model": " "},
        {"prompt_version": ""},
        {"tokens_in": -1},
        {"tokens_out": -1},
        {"tokens_in": True},
    ],
)
def test_validate_summary_draft_rejects_bad_drafts(overrides: dict) -> None:
    with pytest.raises(SummaryValidationError):
        validate_summary_draft(_draft(**overrides), headline_only=False)


def test_validate_summary_draft_accepts_missing_summary_for_headline_only() -> None:
    draft = validate_summary_draft(_draft(summary=None, tokens_out=0), headline_only=True)
    assert draft.summary is None
    assert draft.tokens_out == 0
