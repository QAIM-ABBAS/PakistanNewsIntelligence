"""Phase 5 Persian writing stage: output validation, token logging and daily spend cap."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.base import ArticleForWriting, SummaryDraft
from app.ai.fake import FakeAIProvider
from app.core.statuses import BodyOrigin, ItemStatus
from app.db.models import Output
from app.db.repositories import Repositories
from app.pipeline.runner import run_stage_once
from app.pipeline.write import WriteStage
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source

NEXT_MIDNIGHT = datetime(2026, 12, 28, 0, 0, tzinfo=UTC)


def _outputs(session_factory: sessionmaker[Session]) -> list[Output]:
    with session_factory() as session:
        return list(session.scalars(select(Output).order_by(Output.id)))


def test_write_stage_creates_persian_output_with_provenance_and_logs_tokens(
    session_factory: sessionmaker[Session], caplog
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="Pakistan and Iran sign trade agreement",
        body="The ministers met in Islamabad and signed the agreement.",
        language="en",
        status=ItemStatus.SELECTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(model="fake-writer", prompt_version="writing-v1")

    with caplog.at_level(logging.INFO, logger="app.pipeline.write"):
        outcome = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW)

    assert outcome is not None
    assert outcome.status == ItemStatus.READY
    assert outcome.error is None
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.READY
    assert stored.attempts == 0
    assert stored.next_retry_at is None
    assert stored.last_error is None

    assert len(ai.calls) == 1
    call = ai.calls[0]
    assert call.title == "Pakistan and Iran sign trade agreement"
    assert call.body == "The ministers met in Islamabad and signed the agreement."
    assert call.body_origin == BodyOrigin.FEED
    assert call.source_name == "Fake News"
    assert call.language == "en"
    assert call.url == "https://example.test/news/1"

    outputs = _outputs(session_factory)
    assert len(outputs) == 1
    output = outputs[0]
    assert output.item_id == item.id
    assert output.title_text == "[ترجمه آزمایشی] Pakistan and Iran sign trade agreement"
    assert output.body_text is not None
    assert "خلاصه آزمایشی" in output.body_text
    assert output.model == "fake-writer"
    assert output.prompt_version == "writing-v1"
    assert output.tokens_in > 0
    assert output.tokens_out > 0
    assert output.created_at == NOW
    assert output.created_at.tzinfo is not None

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "writing item" in message
        and "tokens_in=" in message
        and "tokens_out=" in message
        and "estimated_cost_usd=" in message
        and "fake-writer" in message
        for message in messages
    )


def test_headline_only_item_has_translated_title_but_no_summary(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        title="Headline only",
        body=None,
        status=ItemStatus.SELECTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(
        write_handler=lambda article: SummaryDraft(
            title="تیتر ترجمه‌شده",
            summary="مدل نباید خلاصه بسازد",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=20,
            tokens_out=8,
        )
    )

    outcome = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW)

    assert outcome is not None
    assert outcome.status == ItemStatus.READY
    stored = fetch_item(session_factory, item.id)
    assert stored.body_origin == BodyOrigin.NONE
    outputs = _outputs(session_factory)
    assert len(outputs) == 1
    assert outputs[0].title_text == "تیتر ترجمه‌شده"
    assert outputs[0].body_text is None
    assert outputs[0].tokens_in == 20
    assert outputs[0].tokens_out == 8
    # Link/source remain on the item for the Phase 6 message template.
    assert stored.canonical_url == "https://example.test/news/1"
    with session_factory() as session:
        loaded = Repositories.for_session(session).items.get(item.id)
        assert loaded is not None
        assert loaded.source.name == "Fake News"


def test_invalid_writing_output_retries_then_succeeds(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED, fetched_at=NOW)
    responses = [
        SummaryDraft(
            title="   ",
            summary="خلاصه",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=10,
            tokens_out=5,
        ),
        SummaryDraft(
            title="عنوان درست",
            summary="خلاصه درست",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=10,
            tokens_out=5,
        ),
    ]

    def handler(article: ArticleForWriting) -> SummaryDraft:
        return responses.pop(0)

    ai = FakeAIProvider(write_handler=handler)
    stage = WriteStage()
    first = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.SELECTED
    assert first.attempts == 1
    assert first.error is not None and "invalid writing output" in first.error
    stored = fetch_item(session_factory, item.id)
    assert stored.next_retry_at == NOW + timedelta(seconds=30)
    assert stored.last_error is not None
    assert _outputs(session_factory) == []

    second = run_stage_once(session_factory, stage, ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None
    assert second.status == ItemStatus.READY
    assert second.error is None
    stored = fetch_item(session_factory, item.id)
    assert stored.attempts == 0
    assert stored.next_retry_at is None
    assert stored.last_error is None
    outputs = _outputs(session_factory)
    assert len(outputs) == 1
    assert outputs[0].title_text == "عنوان درست"
    assert outputs[0].body_text == "خلاصه درست"


def test_invalid_writing_output_fails_after_three_attempts(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED, fetched_at=NOW)
    ai = FakeAIProvider(
        write_handler=lambda article: SummaryDraft(
            title="عنوان",
            summary=None,
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=10,
            tokens_out=0,
        )
    )
    stage = WriteStage()

    first = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert first is not None and first.status == ItemStatus.SELECTED
    second = run_stage_once(session_factory, stage, ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None and second.attempts == 2
    third = run_stage_once(session_factory, stage, ai=ai, now=NOW + timedelta(seconds=90))
    assert third is not None
    assert third.status == ItemStatus.FAILED
    assert third.attempts == 3
    assert third.error is not None and "summary is required" in third.error
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.FAILED
    assert _outputs(session_factory) == []


def test_daily_spend_limit_defers_until_next_utc_day(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    earlier = seed_item(
        session_factory,
        url="https://example.test/news/earlier",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        Repositories.for_session(session).outputs.create(
            item_id=earlier.id,
            title_text="عنوان قبلی",
            body_text="خلاصه قبلی",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=500_000,
            tokens_out=500_000,
            created_at=NOW,
        )
    item = seed_item(
        session_factory,
        url="https://example.test/news/waiting",
        status=ItemStatus.SELECTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(model="fake-writer", prompt_version="writing-v1")
    stage = WriteStage(
        daily_spend_limit_usd=Decimal("1.00"),
        input_price_per_million_usd=Decimal("1"),
        output_price_per_million_usd=Decimal("1"),
    )

    outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    assert outcome.attempts == 0
    assert outcome.error is not None and "daily AI spend limit reached" in outcome.error
    assert ai.calls == []
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.SELECTED
    assert stored.attempts == 0
    assert stored.next_retry_at == NEXT_MIDNIGHT
    assert stored.last_error is not None and "daily AI spend limit reached" in stored.last_error
    assert len(_outputs(session_factory)) == 1

    # Still deferred before the next UTC day starts.
    assert run_stage_once(session_factory, stage, ai=ai, now=NOW + timedelta(hours=1)) is None

    # The next UTC day starts with a fresh budget; yesterday's tokens do not count.
    next_day = run_stage_once(session_factory, stage, ai=ai, now=NEXT_MIDNIGHT)
    assert next_day is not None
    assert next_day.status == ItemStatus.READY
    assert next_day.error is None
    assert len(ai.calls) == 1
    outputs = _outputs(session_factory)
    assert len(outputs) == 2
    assert outputs[-1].item_id == item.id
    assert outputs[-1].created_at == NEXT_MIDNIGHT


def test_spend_just_below_limit_is_allowed_and_previous_day_outputs_ignored(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    older_item = seed_item(
        session_factory,
        url="https://example.test/news/yesterday",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        repos.outputs.create(
            item_id=older_item.id,
            title_text="عنوان دیروز",
            body_text="خلاصه دیروز",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=10_000_000,
            tokens_out=10_000_000,
            created_at=NOW - timedelta(days=1),
        )
    today_item = seed_item(
        session_factory,
        url="https://example.test/news/today",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        Repositories.for_session(session).outputs.create(
            item_id=today_item.id,
            title_text="عنوان امروز",
            body_text="خلاصه امروز",
            model="fake-writer",
            prompt_version="writing-v1",
            tokens_in=499_999,
            tokens_out=0,
            created_at=NOW - timedelta(seconds=1),
        )
    with session_factory() as session:
        totals = Repositories.for_session(session).outputs.token_totals_between(
            start=datetime(2026, 12, 27, 0, 0, tzinfo=UTC),
            end=NEXT_MIDNIGHT,
        )
        assert totals == (499_999, 0)

    waiting = seed_item(
        session_factory,
        url="https://example.test/news/waiting",
        status=ItemStatus.SELECTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(model="fake-writer", prompt_version="writing-v1")
    stage = WriteStage(
        daily_spend_limit_usd=Decimal("0.50"),
        input_price_per_million_usd=Decimal("1"),
        output_price_per_million_usd=Decimal("1"),
    )

    outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.READY
    assert outcome.error is None
    assert fetch_item(session_factory, waiting.id).status == ItemStatus.READY
    assert len(ai.calls) == 1


def test_zero_daily_limit_defers_without_calling_ai(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED, fetched_at=NOW)
    ai = FakeAIProvider()
    stage = WriteStage(daily_spend_limit_usd=Decimal("0"))
    outcome = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.SELECTED
    assert outcome.error is not None and "daily AI spend limit reached" in outcome.error
    assert ai.calls == []
    stored = fetch_item(session_factory, item.id)
    assert stored.next_retry_at == NEXT_MIDNIGHT
    assert stored.attempts == 0


def test_write_stage_is_idempotent(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED, fetched_at=NOW)
    ai = FakeAIProvider()
    stage = WriteStage()

    first = run_stage_once(session_factory, stage, ai=ai, now=NOW)
    assert first is not None and first.status == ItemStatus.READY
    assert run_stage_once(session_factory, stage, ai=ai, now=NOW) is None
    assert fetch_item(session_factory, item.id).status == ItemStatus.READY
    assert len(ai.calls) == 1
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Output)) == 1


def test_write_stage_rejects_invalid_spend_configuration() -> None:
    for kwargs in (
        {"daily_spend_limit_usd": "-1"},
        {"daily_spend_limit_usd": "nan"},
        {"input_price_per_million_usd": "-0.1"},
        {"output_price_per_million_usd": "not-a-number"},
    ):
        try:
            WriteStage(**kwargs)  # type: ignore[arg-type]
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {kwargs}")
