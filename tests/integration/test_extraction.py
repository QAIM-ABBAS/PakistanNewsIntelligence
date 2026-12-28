"""Integration tests for Phase 3 extraction: thresholds, page fallback and origins."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import BodyOrigin, ItemStatus
from app.entrypoints.processor import run_processor_loop
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import run_stage_once
from app.sources.config import SourceConfig
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source

FETCH_SOURCE = SourceConfig(
    id="full-fa",
    name="Full Source",
    type="rss",
    url="https://full.test/rss",
    language="fa",
    enabled=True,
    fetch_pages=True,
)
FEED_ONLY_SOURCE = SourceConfig(
    id="feed-only-fa",
    name="Feed Only Source",
    type="rss",
    url="https://feedonly.test/rss",
    language="fa",
    enabled=True,
    fetch_pages=False,
)


class FakePageExtractor:
    def __init__(self, texts: dict[str, str | None] | None = None) -> None:
        self.texts = texts or {}
        self.calls: list[str] = []

    def extract_text(self, url: str) -> str | None:
        self.calls.append(url)
        return self.texts.get(url)


def test_extract_stage_keeps_long_feed_text_without_page_fetch(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    long_body = "x" * 500
    item = seed_item(session_factory, source_id=FETCH_SOURCE.id, body=long_body)
    extractor = FakePageExtractor({item.canonical_url: "page should not be fetched"})
    stage = ExtractStage(extractor, min_chars=500)

    outcome = run_stage_once(session_factory, stage, now=NOW)
    assert outcome is not None and outcome.status == ItemStatus.EXTRACTED
    stored = fetch_item(session_factory, item.id)
    assert stored.body == long_body
    assert stored.body_origin == BodyOrigin.FEED
    assert stored.status == ItemStatus.EXTRACTED
    assert extractor.calls == []


def test_extract_stage_fetches_page_when_feed_text_is_short(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    item = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        language="fa",
        body="خلاصه کوتاه",
        body_origin=BodyOrigin.FEED,
    )
    page_text = "متن کامل صفحه " * 60
    extractor = FakePageExtractor({item.canonical_url: page_text.strip()})
    stage = ExtractStage(extractor, min_chars=500)

    outcome = run_stage_once(session_factory, stage, now=NOW)
    assert outcome is not None and outcome.status == ItemStatus.EXTRACTED
    stored = fetch_item(session_factory, item.id)
    assert stored.body == page_text.strip()
    assert stored.body_origin == BodyOrigin.PAGE
    assert stored.attempts == 0
    assert stored.last_error is None
    assert extractor.calls == [item.canonical_url]


def test_extract_stage_threshold_is_configurable(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    item = seed_item(session_factory, source_id=FETCH_SOURCE.id, body="x" * 20)
    extractor = FakePageExtractor({item.canonical_url: "y" * 1000})
    stage = ExtractStage(extractor, min_chars=10)

    run_stage_once(session_factory, stage, now=NOW)
    stored = fetch_item(session_factory, item.id)
    assert stored.body == "x" * 20  # short by default, enough for min_chars=10
    assert stored.body_origin == BodyOrigin.FEED
    assert extractor.calls == []


def test_feed_only_source_never_fetches_pages(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory, FEED_ONLY_SOURCE)
    short = seed_item(
        session_factory,
        source_id=FEED_ONLY_SOURCE.id,
        url="https://feedonly.test/news/1",
        body="feed summary",
        body_origin=BodyOrigin.FEED,
    )
    headline = seed_item(
        session_factory,
        source_id=FEED_ONLY_SOURCE.id,
        url="https://feedonly.test/news/2",
        body=None,
        body_origin=BodyOrigin.NONE,
    )
    extractor = FakePageExtractor(
        {
            short.canonical_url: "page text must not be used",
            headline.canonical_url: "page text must not be used",
        }
    )
    stage = ExtractStage(extractor, min_chars=500)

    first = run_stage_once(session_factory, stage, now=NOW)
    second = run_stage_once(session_factory, stage, now=NOW)
    assert first is not None and first.status == ItemStatus.EXTRACTED
    assert second is not None and second.status == ItemStatus.EXTRACTED
    assert extractor.calls == []

    stored_short = fetch_item(session_factory, short.id)
    assert stored_short.body == "feed summary"
    assert stored_short.body_origin == BodyOrigin.FEED
    stored_headline = fetch_item(session_factory, headline.id)
    assert stored_headline.body is None
    assert stored_headline.body_origin == BodyOrigin.NONE
    assert stored_headline.status == ItemStatus.EXTRACTED


def test_playwright_source_never_fetches_pages_in_extract_stage(
    session_factory: sessionmaker[Session],
) -> None:
    playwright_source = SourceConfig(
        id="playwright-fa",
        name="Playwright Source",
        type="playwright",
        url="https://playwright.test/search?q=test",
        language="fa",
        enabled=True,
        fetch_pages=True,
        listing_link_selector="li a",
    )
    seed_source(session_factory, playwright_source)
    item = seed_item(
        session_factory,
        source_id=playwright_source.id,
        url="https://playwright.test/news/1",
        body="short",
        body_origin=BodyOrigin.PAGE,
    )
    extractor = FakePageExtractor({item.canonical_url: "page text must not be used"})
    stage = ExtractStage(extractor, min_chars=500)

    outcome = run_stage_once(session_factory, stage, now=NOW)
    assert outcome is not None and outcome.status == ItemStatus.EXTRACTED
    assert extractor.calls == []
    stored = fetch_item(session_factory, item.id)
    assert stored.body == "short"
    assert stored.body_origin == BodyOrigin.PAGE


def test_page_failure_keeps_feed_text_or_becomes_headline_only(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    with_feed = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://full.test/news/1",
        body="short feed text",
        body_origin=BodyOrigin.FEED,
    )
    without_feed = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://full.test/news/2",
        body=None,
        body_origin=BodyOrigin.NONE,
    )
    extractor = FakePageExtractor({})  # every page fetch/extraction returns None
    stage = ExtractStage(extractor, min_chars=500)

    run_stage_once(session_factory, stage, now=NOW)
    run_stage_once(session_factory, stage, now=NOW)

    stored_with_feed = fetch_item(session_factory, with_feed.id)
    assert stored_with_feed.body == "short feed text"
    assert stored_with_feed.body_origin == BodyOrigin.FEED
    assert stored_with_feed.status == ItemStatus.EXTRACTED
    assert stored_with_feed.last_error is None

    stored_without_feed = fetch_item(session_factory, without_feed.id)
    assert stored_without_feed.body is None
    assert stored_without_feed.body_origin == BodyOrigin.NONE
    assert stored_without_feed.status == ItemStatus.EXTRACTED
    assert stored_without_feed.last_error is None
    assert extractor.calls == [with_feed.canonical_url, without_feed.canonical_url]


def test_shorter_page_text_does_not_replace_longer_feed_text(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    feed_text = "f" * 100
    item = seed_item(session_factory, source_id=FETCH_SOURCE.id, body=feed_text)
    extractor = FakePageExtractor({item.canonical_url: "tiny page"})
    stage = ExtractStage(extractor, min_chars=500)

    run_stage_once(session_factory, stage, now=NOW)
    stored = fetch_item(session_factory, item.id)
    assert stored.body == feed_text
    assert stored.body_origin == BodyOrigin.FEED
    assert extractor.calls == [item.canonical_url]


def test_google_news_wrapper_is_not_fetched_but_decoded_page_is(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    wrapper = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://news.google.com/rss/articles/CBMiStory",
        body=None,
        body_origin=BodyOrigin.NONE,
    )
    decoded = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://publisher.test/news/story",
        body=None,
        body_origin=BodyOrigin.NONE,
    )
    page_text = "publisher article body " * 40
    extractor = FakePageExtractor(
        {
            wrapper.canonical_url: "must not be called",
            decoded.canonical_url: page_text.strip(),
        }
    )
    stage = ExtractStage(extractor, min_chars=500)

    run_stage_once(session_factory, stage, now=NOW)
    run_stage_once(session_factory, stage, now=NOW)

    stored_wrapper = fetch_item(session_factory, wrapper.id)
    assert stored_wrapper.status == ItemStatus.EXTRACTED
    assert stored_wrapper.body is None
    assert stored_wrapper.body_origin == BodyOrigin.NONE
    stored_decoded = fetch_item(session_factory, decoded.id)
    assert stored_decoded.status == ItemStatus.EXTRACTED
    assert stored_decoded.body == page_text.strip()
    assert stored_decoded.body_origin == BodyOrigin.PAGE
    assert extractor.calls == [decoded.canonical_url]


def test_processor_loop_drains_new_items_with_extraction_stage(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, FETCH_SOURCE)
    first = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://full.test/news/1",
        body="short",
    )
    second = seed_item(
        session_factory,
        source_id=FETCH_SOURCE.id,
        url="https://full.test/news/2",
        body=None,
        body_origin=BodyOrigin.NONE,
    )
    extractor = FakePageExtractor(
        {
            first.canonical_url: "p" * 600,
            second.canonical_url: "q" * 600,
        }
    )
    stage = ExtractStage(extractor, min_chars=500)

    run_processor_loop(
        session_factory,
        stage,
        poll_seconds=0,
        max_cycles=1,
    )

    assert fetch_item(session_factory, first.id).status == ItemStatus.EXTRACTED
    assert fetch_item(session_factory, first.id).body_origin == BodyOrigin.PAGE
    assert fetch_item(session_factory, second.id).status == ItemStatus.EXTRACTED
    assert fetch_item(session_factory, second.id).body_origin == BodyOrigin.PAGE
    assert set(extractor.calls) == {first.canonical_url, second.canonical_url}
    # Running again finds no NEW items.
    assert run_stage_once(session_factory, stage) is None
