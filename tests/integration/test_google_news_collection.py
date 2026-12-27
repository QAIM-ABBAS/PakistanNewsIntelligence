"""Integration tests for Google News collection with the persistent decode cache."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import BodyOrigin, ItemStatus
from app.db.cache import GoogleNewsLinkCache
from app.db.models import GoogleNewsLink, Item
from app.db.repositories import Repositories
from app.pipeline.collection import collect_source
from app.sources.config import SourceConfig
from app.sources.google_news import GoogleNewsAdapter
from tests.integration.helpers import NOW

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "google_news"
SEARCH_XML = (FIXTURES / "search.xml").read_text(encoding="utf-8")
WRAPPER_ONE = (FIXTURES / "wrapper_one.html").read_text(encoding="utf-8")
WRAPPER_TWO = (FIXTURES / "wrapper_two.html").read_text(encoding="utf-8")
BATCH_ONE = (FIXTURES / "batch_one.txt").read_text(encoding="utf-8")
BATCH_TWO = (FIXTURES / "batch_two.txt").read_text(encoding="utf-8")

CONFIG = SourceConfig(
    id="google-news-en",
    name="Google News (English)",
    type="google_news",
    url="https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en",
    language="en",
    enabled=False,
    fetch_interval_seconds=600,
    fetch_pages=True,
)


def _handler(
    requests: list[httpx.Request],
    *,
    fail_first: bool = False,
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET" and request.url.path == "/rss/search":
            return httpx.Response(200, text=SEARCH_XML)
        if request.method == "GET" and request.url.path == "/rss/articles/CBMiStoryOne":
            if fail_first:
                return httpx.Response(503, text="temporary block")
            return httpx.Response(200, text=WRAPPER_ONE)
        if request.method == "GET" and request.url.path == "/rss/articles/CBMiStoryTwo":
            return httpx.Response(200, text=WRAPPER_TWO)
        if request.method == "POST":
            body = unquote(request.content.decode("utf-8"))
            return httpx.Response(200, text=BATCH_ONE if "CBMiStoryOne" in body else BATCH_TWO)
        raise AssertionError(f"unexpected request {request.url}")

    return httpx.MockTransport(handle)


def test_google_news_collection_decodes_once_with_database_cache(
    session_factory: sessionmaker[Session],
) -> None:
    cache = GoogleNewsLinkCache(session_factory)
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_handler(requests)) as client:
        adapter = GoogleNewsAdapter(CONFIG, client=client, cache=cache, request_interval_seconds=0)
        outcome = collect_source(session_factory, CONFIG, adapter, now=NOW)

    assert outcome.error is None
    assert (outcome.fetched, outcome.inserted, outcome.duplicates) == (2, 2, 0)
    assert len(requests) == 5
    with session_factory() as session:
        items = list(session.scalars(select(Item).order_by(Item.id)))
        assert [item.canonical_url for item in items] == [
            "https://publisher-one.test/news/story-one",
            "https://publisher-two.test/news/story-two",
        ]
        assert [item.title for item in items] == [
            "Pakistan story one - Publisher One",
            "Pakistan story two - Publisher Two",
        ]
        assert all(item.body is None for item in items)
        assert all(item.body_origin == BodyOrigin.NONE for item in items)
        assert all(item.status == ItemStatus.NEW for item in items)
        assert all(item.language == "en" for item in items)
        links = list(session.scalars(select(GoogleNewsLink).order_by(GoogleNewsLink.google_url)))
        assert [link.google_url for link in links] == [
            "https://news.google.com/rss/articles/CBMiStoryOne",
            "https://news.google.com/rss/articles/CBMiStoryTwo",
        ]
        assert all(link.decoded_url is not None and link.error is None for link in links)

    # Second collection run: cached decodes mean only the feed is fetched again.
    requests.clear()
    later = NOW + timedelta(minutes=10)
    with httpx.Client(transport=_handler(requests)) as client:
        adapter = GoogleNewsAdapter(CONFIG, client=client, cache=cache, request_interval_seconds=0)
        again = collect_source(session_factory, CONFIG, adapter, now=later)

    assert again.error is None
    assert (again.fetched, again.inserted, again.duplicates) == (2, 0, 2)
    assert [(r.method, r.url.path) for r in requests] == [("GET", "/rss/search")]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 2
        assert session.scalar(select(func.count()).select_from(GoogleNewsLink)) == 2
        source = Repositories.for_session(session).sources.get(CONFIG.id)
        assert source is not None
        assert source.last_success_at == later
        assert source.last_error is None


def test_google_news_decode_failure_keeps_wrapper_and_continues(
    session_factory: sessionmaker[Session],
) -> None:
    cache = GoogleNewsLinkCache(session_factory)
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_handler(requests, fail_first=True)) as client:
        adapter = GoogleNewsAdapter(CONFIG, client=client, cache=cache, request_interval_seconds=0)
        outcome = collect_source(session_factory, CONFIG, adapter, now=NOW)

    assert outcome.error is None
    assert outcome.inserted == 2
    with session_factory() as session:
        first, second = list(session.scalars(select(Item).order_by(Item.id)))
        # Failed decode: wrapper URL (tracking stripped) and headline-only.
        assert first.canonical_url == "https://news.google.com/rss/articles/CBMiStoryOne"
        assert first.title == "Pakistan story one - Publisher One"
        assert first.body is None
        assert first.body_origin == BodyOrigin.NONE
        # The other item in the same feed still decoded normally.
        assert second.canonical_url == "https://publisher-two.test/news/story-two"
        failed = session.get(GoogleNewsLink, "https://news.google.com/rss/articles/CBMiStoryOne")
        assert failed is not None
        assert failed.decoded_url is None
        assert failed.error is not None and "503" in failed.error

    # The failed link is cached too: a second pass does not hammer Google again.
    requests.clear()
    with httpx.Client(transport=_handler(requests, fail_first=True)) as client:
        adapter = GoogleNewsAdapter(CONFIG, client=client, cache=cache, request_interval_seconds=0)
        again = collect_source(session_factory, CONFIG, adapter, now=NOW + timedelta(minutes=10))
    assert again.error is None
    assert (again.fetched, again.inserted, again.duplicates) == (2, 0, 2)
    assert [(r.method, r.url.path) for r in requests] == [("GET", "/rss/search")]
