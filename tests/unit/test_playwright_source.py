"""Unit tests for the Playwright listing adapter (no live browser/network)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.sources.config import SourceConfig
from app.sources.playwright import (
    ArticleSnapshot,
    ListingLink,
    PlaywrightAdapter,
    PlaywrightError,
    parse_published_at,
)


def _config(**overrides: object) -> SourceConfig:
    values: dict[str, object] = {
        "id": "pw-fa",
        "name": "Playwright Source",
        "type": "playwright",
        "url": "https://site.test/search?q=test",
        "language": "fa",
        "enabled": True,
        "fetch_interval_seconds": 300,
        "fetch_pages": False,
        "listing_link_selector": "li.news .desc h3 a",
        "article_text_selector": ".item-text",
        "article_title_selector": "h1.title",
        "max_items": 20,
        "site_delay_seconds": 2.0,
        "ignore_robots": True,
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


class FakeBrowserSession:
    def __init__(
        self,
        links: list[ListingLink] | Exception,
        articles: dict[str, ArticleSnapshot] | None = None,
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self.links = links
        self.articles = articles or {}
        self.errors = errors or {}
        self.entered = 0
        self.listing_calls: list[tuple[str, str, int]] = []
        self.article_calls: list[tuple[str, str | None, str | None, str | None, int]] = []

    def __enter__(self) -> FakeBrowserSession:
        self.entered += 1
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def fetch_links(self, url: str, *, selector: str, timeout_ms: int) -> list[ListingLink]:
        self.listing_calls.append((url, selector, timeout_ms))
        if isinstance(self.links, Exception):
            raise self.links
        return list(self.links)

    def fetch_article(
        self,
        url: str,
        *,
        text_selector: str | None,
        title_selector: str | None,
        published_at_selector: str | None,
        timeout_ms: int,
    ) -> ArticleSnapshot:
        self.article_calls.append(
            (url, text_selector, title_selector, published_at_selector, timeout_ms)
        )
        if url in self.errors:
            raise self.errors[url]
        return self.articles[url]


def _robots_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[httpx.Client, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(wrapped)), requests


def test_adapter_collects_capped_unique_articles_with_dates_and_text() -> None:
    links = [
        ListingLink("https://site.test/news/1", "First from listing"),
        ListingLink("https://site.test/news/1?utm_source=search", "Duplicate link"),
        ListingLink("https://site.test/news/2", "  Second   title  "),
        ListingLink("https://site.test/news/3", ""),
        ListingLink("mailto:tip@site.test", "Not an article"),
        ListingLink("https://site.test/news/4", "Fourth should be capped"),
    ]
    articles = {
        "https://site.test/news/1": ArticleSnapshot(
            text="Article one body",
            title_candidates=("Article one title",),
            published_candidates=("2026-12-28T16:31:33Z",),
        ),
        "https://site.test/news/2": ArticleSnapshot(
            text="Article two body",
            title_candidates=("Article two title",),
            published_candidates=("2026-12-28T20:01:00+03:30",),
        ),
        "https://site.test/news/3": ArticleSnapshot(
            text="Article three body",
            title_candidates=("Article three title",),
            published_candidates=("2026-12-28T15:36:35Z",),
        ),
    }
    session = FakeBrowserSession(links, articles)
    adapter = PlaywrightAdapter(
        _config(max_items=3),
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )

    items = adapter.fetch_items()

    assert session.entered == 1
    assert session.listing_calls == [
        ("https://site.test/search?q=test", "li.news .desc h3 a", 30000)
    ]
    assert [call[0] for call in session.article_calls] == [
        "https://site.test/news/1",
        "https://site.test/news/2",
        "https://site.test/news/3",
    ]
    assert session.article_calls[0] == (
        "https://site.test/news/1",
        ".item-text",
        "h1.title",
        None,
        30000,
    )
    assert [item.title for item in items] == [
        "First from listing",
        "Second title",
        "Article three title",
    ]
    assert [item.text for item in items] == [
        "Article one body",
        "Article two body",
        "Article three body",
    ]
    assert items[0].published_at == datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC)
    assert items[1].published_at == datetime(2026, 12, 28, 16, 31, 0, tzinfo=UTC)
    assert items[2].published_at == datetime(2026, 12, 28, 15, 36, 35, tzinfo=UTC)


def test_adapter_skips_failed_articles_and_links_without_title() -> None:
    links = [
        ListingLink("https://site.test/news/1", "Will fail"),
        ListingLink("https://site.test/news/2", "Good"),
        ListingLink("https://site.test/news/3", ""),
    ]
    articles = {
        "https://site.test/news/2": ArticleSnapshot(text="Second body"),
        "https://site.test/news/3": ArticleSnapshot(text="Third body"),
    }
    session = FakeBrowserSession(
        links,
        articles,
        errors={"https://site.test/news/1": PlaywrightError("timed out")},
    )
    adapter = PlaywrightAdapter(
        _config(),
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )

    items = adapter.fetch_items()

    assert [item.url for item in items] == ["https://site.test/news/2"]
    assert items[0].title == "Good"
    assert items[0].text == "Second body"
    assert items[0].published_at is None


def test_adapter_raises_when_listing_fails() -> None:
    session = FakeBrowserSession(RuntimeError("listing timeout"))
    adapter = PlaywrightAdapter(
        _config(),
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )
    with pytest.raises(PlaywrightError, match="failed to load listing"):
        adapter.fetch_items()
    assert session.entered == 1


def test_adapter_respects_robots_for_listing_and_articles() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow: /search\nDisallow: /news/2\n")

    client, requests = _robots_client(handler)
    session = FakeBrowserSession([])
    adapter = PlaywrightAdapter(
        _config(ignore_robots=False),
        client=client,
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )
    with pytest.raises(PlaywrightError, match="robots.txt disallows listing URL"):
        adapter.fetch_items()
    assert session.entered == 0
    assert [request.url.path for request in requests] == ["/robots.txt"]

    def allow_listing_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow: /news/2\n")

    client, requests = _robots_client(allow_listing_handler)
    session = FakeBrowserSession(
        [
            ListingLink("https://site.test/news/1", "Allowed"),
            ListingLink("https://site.test/news/2", "Disallowed"),
        ],
        {
            "https://site.test/news/1": ArticleSnapshot(text="Allowed body"),
            "https://site.test/news/2": ArticleSnapshot(text="Must not be opened"),
        },
    )
    adapter = PlaywrightAdapter(
        _config(url="https://site.test/list", ignore_robots=False),
        client=client,
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )
    items = adapter.fetch_items()
    assert [item.url for item in items] == ["https://site.test/news/1"]
    assert [call[0] for call in session.article_calls] == ["https://site.test/news/1"]
    assert [request.url.path for request in requests] == ["/robots.txt"]


def test_adapter_missing_robots_txt_allows_fetch() -> None:
    client, requests = _robots_client(lambda request: httpx.Response(404))
    session = FakeBrowserSession([], {})
    adapter = PlaywrightAdapter(
        _config(ignore_robots=False),
        client=client,
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )
    assert adapter.fetch_items() == []
    assert session.entered == 1
    assert [request.url.path for request in requests] == ["/robots.txt"]


def test_adapter_ignore_robots_skips_robots_requests() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("robots.txt must not be requested when ignore_robots is true")

    client, requests = _robots_client(handler)
    session = FakeBrowserSession([ListingLink("https://site.test/news/1", "One")], {})
    adapter = PlaywrightAdapter(
        _config(ignore_robots=True),
        client=client,
        session_factory=lambda: session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
    )
    session.articles["https://site.test/news/1"] = ArticleSnapshot(text="Body")
    items = adapter.fetch_items()
    assert [item.title for item in items] == ["One"]
    assert requests == []


def test_adapter_paces_listing_and_article_navigations() -> None:
    clock = _FakeClock()
    links = [
        ListingLink("https://site.test/news/1", "One"),
        ListingLink("https://site.test/news/2", "Two"),
        ListingLink("https://site.test/news/3", "Three"),
    ]
    articles = {
        link.url: ArticleSnapshot(text=f"Body {index}") for index, link in enumerate(links, start=1)
    }
    session = FakeBrowserSession(links, articles)
    adapter = PlaywrightAdapter(
        _config(site_delay_seconds=2.0),
        session_factory=lambda: session,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    items = adapter.fetch_items()
    assert len(items) == 3
    assert clock.sleeps == [2.0, 2.0, 2.0]


def test_adapter_requires_playwright_source_config() -> None:
    with pytest.raises(ValueError, match="playwright source"):
        PlaywrightAdapter(_config(type="rss"))
    constructed = _config()
    object.__setattr__(constructed, "listing_link_selector", None)
    with pytest.raises(ValueError, match="listing_link_selector"):
        PlaywrightAdapter(constructed)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-28T16:31:33Z", datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC)),
        ("2026-12-28T20:01:33+03:30", datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC)),
        (
            "Mon, 28 Dec 2026 16:31:33 GMT",
            datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC),
        ),
        ("2026-12-28T16:31:33", datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC)),
    ],
)
def test_parse_published_at_accepts_common_formats(raw: str, expected: datetime) -> None:
    assert parse_published_at((raw,)) == expected


def test_parse_published_at_uses_first_valid_candidate_or_none() -> None:
    expected = datetime(2026, 12, 28, 16, 31, 33, tzinfo=UTC)
    assert parse_published_at(("not a date", "2026-12-28T16:31:33Z")) == expected
    assert parse_published_at(()) is None
    assert parse_published_at(("not a date", "۱۴۰۵/۱۰/۰۷")) is None
