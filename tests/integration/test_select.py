"""Phase 4 selection stage: keyword pre-filter, validated AI JSON and thresholds."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.filters import SelectionSettings
from app.core.statuses import ItemStatus
from app.pipeline.runner import run_stage_once
from app.pipeline.select import SelectStage
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source


def _stage(**kwargs) -> SelectStage:
    if "keywords" not in kwargs:
        kwargs["keywords"] = ("پاکستان", "Pakistan")
    if "selection" not in kwargs:
        kwargs["selection"] = SelectionSettings()
    return SelectStage(**kwargs)


def _score_json(relevance: int, importance: int = 4, category: str = "politics") -> str:
    return json.dumps({"relevance": relevance, "importance": importance, "category": category})


def test_default_select_stage_uses_project_config(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="خبر آزمایشی پاکستان",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider()
    outcome = run_stage_once(session_factory, SelectStage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.SELECTED
    assert stored.importance == 4
    assert stored.category == "politics"
    assert len(ai.score_calls) == 1
    article = ai.score_calls[0]
    assert article.title == "خبر آزمایشی پاکستان"
    assert article.language == "fa"
    assert article.url == item.canonical_url


def test_no_keyword_marks_irrelevant_without_ai_call(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="World football final results",
        body="The team wins the trophy in Madrid.",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider()
    outcome = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.IRRELEVANT
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.IRRELEVANT
    assert stored.importance is None
    assert stored.category is None
    assert ai.score_calls == []


def test_prefilter_needs_no_ai_provider(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="Unrelated international story",
        body="Markets moved in London.",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(session_factory, _stage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.IRRELEVANT
    assert fetch_item(session_factory, item.id).status == ItemStatus.IRRELEVANT


def test_keyword_in_body_handles_arabic_variants_and_zwnj(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="گزارش کوتاه",
        body="این خبر درباره پاكستان است.",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider()
    outcome = run_stage_once(
        session_factory,
        _stage(keywords=("پاکستان",)),
        ai=ai,
        now=NOW,
    )
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    assert fetch_item(session_factory, item.id).status == ItemStatus.SELECTED
    assert len(ai.score_calls) == 1


def test_headline_only_item_can_be_selected(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="Pakistan headline only",
        body=None,
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(session_factory, _stage(), ai=FakeAIProvider(), now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    assert fetch_item(session_factory, item.id).body is None


@pytest.mark.parametrize(
    "relevance,importance,expected",
    [
        (5, 5, ItemStatus.SELECTED),
        (3, 3, ItemStatus.SELECTED),
        (3, 5, ItemStatus.SELECTED),
        (5, 3, ItemStatus.SELECTED),
        (2, 5, ItemStatus.IRRELEVANT),
        (5, 2, ItemStatus.IRRELEVANT),
        (1, 1, ItemStatus.IRRELEVANT),
    ],
)
def test_relevance_and_importance_thresholds(
    session_factory: sessionmaker[Session],
    relevance: int,
    importance: int,
    expected: ItemStatus,
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(score_response=_score_json(relevance, importance, "foreign_relations"))
    outcome = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == expected
    stored = fetch_item(session_factory, item.id)
    assert stored.status == expected
    # Scores are stored even for items filtered out by the threshold.
    assert stored.importance == importance
    assert stored.category == "foreign_relations"


def test_thresholds_come_from_settings(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    ai = FakeAIProvider(score_response=_score_json(4, 4, "economy"))
    strict = _stage(selection=SelectionSettings(min_relevance=5, min_importance=4))
    outcome = run_stage_once(session_factory, strict, ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.IRRELEVANT
    stored = fetch_item(session_factory, item.id)
    assert stored.importance == 4
    assert stored.category == "economy"


def test_valid_category_values_are_accepted(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/category",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(score_response=_score_json(4, 4, "security"))
    outcome = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    assert fetch_item(session_factory, item.id).category == "security"


def test_invalid_score_json_retries_then_fails(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    ai = FakeAIProvider(score_response='{"relevance": 8, "importance": 4, "category": "news"}')

    first = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.DEDUPED
    assert first.attempts == 1
    assert first.error is not None
    stored = fetch_item(session_factory, item.id)
    assert stored.next_retry_at == NOW + timedelta(seconds=30)
    assert stored.importance is None

    assert run_stage_once(session_factory, _stage(), ai=ai, now=NOW + timedelta(seconds=29)) is None
    second = run_stage_once(session_factory, _stage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None and second.attempts == 2
    third = run_stage_once(session_factory, _stage(), ai=ai, now=NOW + timedelta(seconds=90))
    assert third is not None
    assert third.status == ItemStatus.FAILED
    assert third.attempts == 3
    assert third.error is not None
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.FAILED
    assert stored.importance is None


def test_invalid_json_then_valid_succeeds_on_retry(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    responses = ["not json at all", _score_json(4, 4, "politics")]

    def handler(article: object) -> str:
        return responses.pop(0)

    ai = FakeAIProvider(score_handler=handler)
    first = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.DEDUPED
    assert first.error is not None and "not valid JSON" in first.error

    second = run_stage_once(session_factory, _stage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None
    assert second.status == ItemStatus.SELECTED
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.SELECTED
    assert stored.attempts == 0
    assert stored.last_error is None


def test_provider_error_retries_then_succeeds(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    ai = FakeAIProvider(score_fail_times=1, score_error=RuntimeError("nvidia timeout"))

    first = run_stage_once(session_factory, _stage(), ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.DEDUPED
    assert first.attempts == 1
    assert first.error is not None and "nvidia timeout" in first.error

    second = run_stage_once(session_factory, _stage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None
    assert second.status == ItemStatus.SELECTED
    assert fetch_item(session_factory, item.id).status == ItemStatus.SELECTED


def test_missing_ai_provider_fails_permanently(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    outcome = run_stage_once(session_factory, _stage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.FAILED
    assert outcome.attempts == 1
    assert outcome.error is not None and "AI provider" in outcome.error
    assert fetch_item(session_factory, item.id).status == ItemStatus.FAILED


def test_select_stage_is_idempotent(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.DEDUPED, fetched_at=NOW)
    ai = FakeAIProvider()
    stage = _stage()
    first = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert first is not None and first.status == ItemStatus.SELECTED
    assert run_stage_once(session_factory, stage, ai=ai, now=NOW) is None
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.SELECTED
    assert len(ai.score_calls) == 1
