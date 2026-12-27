"""Unit tests for WebPageExtractor: robots rules, timeouts and per-site delays."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app.extraction import (
    PAGE_HEADERS,
    PAGE_USER_AGENT,
    WebPageExtractor,
    make_page_client,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "extraction"
ARTICLE_HTML = (FIXTURES / "article.html").read_text(encoding="utf-8")


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
        headers=PAGE_HEADERS,
    )


def test_fetches_robots_then_article_and_extracts_main_text() -> None:
    requests: list[httpx.Request] = []
    clock = _FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        if request.url.path == "/news/1":
            return httpx.Response(
                200,
                text=ARTICLE_HTML,
                headers={"content-type": "text/html; charset=utf-8"},
            )
        raise AssertionError(f"unexpected request {request.url}")

    extractor = WebPageExtractor(
        _client(handler),
        site_delay_seconds=2.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    text = extractor.extract_text("https://site.test/news/1")

    assert text is not None
    assert "first paragraph of the article fixture" in text
    assert "Home | World" not in text
    assert [request.url.path for request in requests] == ["/robots.txt", "/news/1"]
    assert all(request.headers["user-agent"] == PAGE_USER_AGENT for request in requests)
    assert clock.sleeps == [2.0]


def test_robots_disallow_skips_page_and_is_cached_per_origin() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /news\n")
        raise AssertionError(f"page must not be fetched: {request.url}")

    extractor = WebPageExtractor(
        _client(handler), site_delay_seconds=0, extract_fn=lambda html, url: "should not run"
    )
    assert extractor.extract_text("https://site.test/news/1") is None
    assert extractor.extract_text("https://site.test/news/2") is None
    assert [request.url.path for request in requests] == ["/robots.txt"]


def test_missing_robots_txt_allows_page_fetch() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="not found")
        if request.url.path == "/news/1":
            return httpx.Response(
                200,
                text="<html><body><p>hello</p></body></html>",
                headers={"content-type": "text/html"},
            )
        raise AssertionError(f"unexpected request {request.url}")

    extractor = WebPageExtractor(
        _client(handler), site_delay_seconds=0, extract_fn=lambda html, url: "page body"
    )
    assert extractor.extract_text("https://site.test/news/1") == "page body"
    assert [request.url.path for request in requests] == ["/robots.txt", "/news/1"]


@pytest.mark.parametrize(
    "robots_handler",
    [
        lambda request: httpx.Response(500, text="server error"),
        lambda request: (_ for _ in ()).throw(
            httpx.ConnectError("connection refused", request=request)
        ),
    ],
)
def test_unreachable_or_server_error_robots_skips_page(
    robots_handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return robots_handler(request)

    extractor = WebPageExtractor(_client(handler), site_delay_seconds=0)
    assert extractor.extract_text("https://site.test/news/1") is None
    assert [request.url.path for request in requests] == ["/robots.txt"]


def test_page_http_errors_timeouts_and_non_html_are_declined() -> None:
    def make_extractor(handler: Callable[[httpx.Request], httpx.Response]) -> WebPageExtractor:
        return WebPageExtractor(
            _client(handler),
            site_delay_seconds=0,
            extract_fn=lambda html, url: "should not extract",
        )

    def status_handler(status: int, content_type: str = "text/html") -> Callable:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(
                status,
                text="<html><body>blocked</body></html>",
                headers={"content-type": content_type},
            )

        return handler

    assert make_extractor(status_handler(403)).extract_text("https://site.test/news/1") is None
    assert make_extractor(status_handler(404)).extract_text("https://site.test/news/1") is None
    assert (
        make_extractor(status_handler(200, "application/pdf")).extract_text(
            "https://site.test/news/1"
        )
        is None
    )

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ReadTimeout("timed out", request=request)

    assert make_extractor(timeout_handler).extract_text("https://site.test/news/1") is None


def test_per_site_delay_applies_between_requests_on_same_host_only() -> None:
    requests: list[httpx.Request] = []
    clock = _FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text="<html><body><p>page</p></body></html>",
            headers={"content-type": "text/html"},
        )

    extractor = WebPageExtractor(
        _client(handler),
        site_delay_seconds=2.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        extract_fn=lambda html, url: "page text",
    )
    assert extractor.extract_text("https://a.test/news/1") == "page text"
    assert extractor.extract_text("https://a.test/news/2") == "page text"
    assert extractor.extract_text("https://b.test/news/1") == "page text"

    assert [(r.url.host, r.url.path) for r in requests] == [
        ("a.test", "/robots.txt"),
        ("a.test", "/news/1"),
        ("a.test", "/news/2"),
        ("b.test", "/robots.txt"),
        ("b.test", "/news/1"),
    ]
    # a.test: robots->page1, page1->page2; b.test: robots->page1. No delay between hosts.
    assert clock.sleeps == [2.0, 2.0, 2.0]


def test_extraction_failure_or_empty_output_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html></html>", headers={"content-type": "text/html"})

    failing = WebPageExtractor(
        _client(handler),
        site_delay_seconds=0,
        extract_fn=lambda html, url: (_ for _ in ()).throw(RuntimeError("bad html")),
    )
    assert failing.extract_text("https://site.test/news/1") is None

    empty = WebPageExtractor(
        _client(handler), site_delay_seconds=0, extract_fn=lambda html, url: "   "
    )
    assert empty.extract_text("https://site.test/news/2") is None


def test_invalid_constructor_values_rejected_and_defaults() -> None:
    with httpx.Client() as client:
        with pytest.raises(ValueError, match="timeout"):
            WebPageExtractor(client, timeout=0)
        with pytest.raises(ValueError, match="site_delay"):
            WebPageExtractor(client, site_delay_seconds=-1)
        with pytest.raises(ValueError, match="max_page_bytes"):
            WebPageExtractor(client, max_page_bytes=0)

    with make_page_client() as client:
        assert client.follow_redirects is True
        assert client.headers["user-agent"] == PAGE_USER_AGENT
        assert client.timeout.connect == 20.0
