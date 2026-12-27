"""Unit tests for the opt-in Google News adapter (saved fixtures, no network)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from app.sources.config import SourceConfig
from app.sources.google_news import (
    GoogleNewsAdapter,
    MemoryDecodeCache,
    is_google_news_wrapper,
)
from app.sources.rss import FeedError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "google_news"
SEARCH_XML = (FIXTURES / "search.xml").read_text(encoding="utf-8")
WRAPPER_ONE = (FIXTURES / "wrapper_one.html").read_text(encoding="utf-8")
WRAPPER_TWO = (FIXTURES / "wrapper_two.html").read_text(encoding="utf-8")
BATCH_ONE = (FIXTURES / "batch_one.txt").read_text(encoding="utf-8")
BATCH_TWO = (FIXTURES / "batch_two.txt").read_text(encoding="utf-8")


def _config(**overrides: object) -> SourceConfig:
    values: dict[str, object] = {
        "id": "google-news-en",
        "name": "Google News (English)",
        "type": "google_news",
        "url": "https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en",
        "language": "en",
        "enabled": False,
        "fetch_interval_seconds": 600,
        "fetch_pages": True,
    }
    values.update(overrides)
    return SourceConfig(**values)  # type: ignore[arg-type]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _happy_handler(requests: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET" and request.url.host == "news.google.com":
            if request.url.path == "/rss/search":
                return httpx.Response(200, text=SEARCH_XML)
            if request.url.path == "/rss/articles/CBMiStoryOne":
                return httpx.Response(200, text=WRAPPER_ONE)
            if request.url.path == "/rss/articles/CBMiStoryTwo":
                return httpx.Response(200, text=WRAPPER_TWO)
        if request.method == "POST" and request.url.path == "/_/DotsSplashUi/data/batchexecute":
            body = unquote(request.content.decode("utf-8"))
            if "CBMiStoryOne" in body:
                return httpx.Response(200, text=BATCH_ONE)
            if "CBMiStoryTwo" in body:
                return httpx.Response(200, text=BATCH_TWO)
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    return handler


def test_adapter_decodes_wrapper_links_with_saved_fixtures() -> None:
    requests: list[httpx.Request] = []
    clock = _FakeClock()
    cache = MemoryDecodeCache()
    with httpx.Client(transport=httpx.MockTransport(_happy_handler(requests))) as client:
        adapter = GoogleNewsAdapter(
            _config(),
            client=client,
            cache=cache,
            request_interval_seconds=2.0,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        items = adapter.fetch_items()

    assert [item.url for item in items] == [
        "https://publisher-one.test/news/story-one?utm_source=google",
        "https://publisher-two.test/news/story-two",
    ]
    assert [item.title for item in items] == [
        "Pakistan story one - Publisher One",
        "Pakistan story two - Publisher Two",
    ]
    # RSS description is just linked headline/source markup, never article text.
    assert all(item.text is None for item in items)
    assert items[0].published_at == datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    assert items[1].published_at == datetime(2026, 12, 26, 9, 30, tzinfo=UTC)

    # One feed request, then two requests per wrapper (page + batchexecute).
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", "/rss/search"),
        ("GET", "/rss/articles/CBMiStoryOne"),
        ("POST", "/_/DotsSplashUi/data/batchexecute"),
        ("GET", "/rss/articles/CBMiStoryTwo"),
        ("POST", "/_/DotsSplashUi/data/batchexecute"),
    ]
    wrapper_request = requests[1]
    assert wrapper_request.url.params["hl"] == "en-US"
    assert wrapper_request.url.params["gl"] == "US"
    assert wrapper_request.url.params["ceid"] == "US:en"
    post = requests[2]
    assert post.headers["content-type"] == "application/x-www-form-urlencoded;charset=UTF-8"
    form_body = unquote(post.content.decode("utf-8"))
    assert form_body.startswith("f.req=")
    assert '"Fbv4je"' in form_body
    assert "US:en" in form_body
    assert "CBMiStoryOne" in form_body
    assert "1700000001" in form_body
    assert "SIG-ONE" in form_body

    # Four decode requests spaced 2 s apart (the feed request is not throttled).
    assert clock.sleeps == [2.0, 2.0, 2.0]

    # Re-fetching with the same cache decodes nothing again.
    clock.sleeps.clear()
    requests.clear()
    with httpx.Client(transport=httpx.MockTransport(_happy_handler(requests))) as client:
        adapter = GoogleNewsAdapter(
            _config(),
            client=client,
            cache=cache,
            request_interval_seconds=2.0,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        again = adapter.fetch_items()
    assert [item.url for item in again] == [item.url for item in items]
    assert [(r.method, r.url.path) for r in requests] == [("GET", "/rss/search")]
    assert clock.sleeps == []


def test_decode_failure_keeps_headline_only_and_is_cached() -> None:
    requests: list[httpx.Request] = []
    clock = _FakeClock()
    cache = MemoryDecodeCache()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/rss/search":
            return httpx.Response(200, text=SEARCH_XML)
        if request.url.path == "/rss/articles/CBMiStoryOne":
            return httpx.Response(429, text="slow down")
        if request.method == "GET" and request.url.path == "/rss/articles/CBMiStoryTwo":
            return httpx.Response(200, text=WRAPPER_TWO)
        if request.method == "POST":
            return httpx.Response(200, text=BATCH_TWO)
        raise AssertionError(f"unexpected request {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = GoogleNewsAdapter(
            _config(),
            client=client,
            cache=cache,
            request_interval_seconds=0,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        items = adapter.fetch_items()
        assert items[0].url == "https://news.google.com/rss/articles/CBMiStoryOne?oc=5"
        assert items[0].text is None
        assert items[1].url == "https://publisher-two.test/news/story-two"
        assert len(requests) == 4  # feed + failed wrapper + good wrapper + good RPC
        cached = cache.get("https://news.google.com/rss/articles/CBMiStoryOne")
        assert cached is not None
        assert cached.decoded_url is None
        assert cached.error is not None and "429" in cached.error

        requests.clear()
        again = adapter.fetch_items()
        # Failed wrapper is not retried and the successful one is served from cache.
        assert [(r.method, r.url.path) for r in requests] == [("GET", "/rss/search")]
        assert again[0].url == "https://news.google.com/rss/articles/CBMiStoryOne?oc=5"
        assert again[1].url == "https://publisher-two.test/news/story-two"


def test_malformed_wrapper_page_falls_back_without_rpc_call() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/rss/search":
            return httpx.Response(200, text=SEARCH_XML)
        return httpx.Response(200, text="<html><body>changed page layout</body></html>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = GoogleNewsAdapter(
            _config(),
            client=client,
            cache=MemoryDecodeCache(),
            request_interval_seconds=0,
        )
        items = adapter.fetch_items()
    assert len(requests) == 3  # feed + one wrapper GET per item, no batchexecute POST
    assert all(item.url.startswith("https://news.google.com/rss/articles/") for item in items)
    assert all(item.text is None for item in items)


def test_feed_failure_still_raises_feed_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="feed error")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = GoogleNewsAdapter(_config(), client=client, cache=MemoryDecodeCache())
        with pytest.raises(FeedError, match="HTTP 500"):
            adapter.fetch_items()


def test_wrapper_detection_accepts_only_google_news_article_links() -> None:
    assert is_google_news_wrapper("https://news.google.com/rss/articles/CBMiStoryOne?oc=5")
    assert is_google_news_wrapper("https://news.google.co.uk/articles/CBMiStoryOne")
    assert not is_google_news_wrapper("https://publisher.test/news/story-one")
    assert not is_google_news_wrapper("https://evilnews.google.com/rss/articles/CBMiX")
    assert not is_google_news_wrapper("https://news.google.com/rss/search?q=Pakistan")
