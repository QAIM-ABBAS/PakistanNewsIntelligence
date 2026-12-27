"""Unit tests for the RSS/Atom adapter (httpx MockTransport, no network)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.sources.config import SourceConfig
from app.sources.rss import USER_AGENT, FeedError, RSSAdapter, html_to_text, make_http_client


def _config(**overrides: object) -> SourceConfig:
    values: dict[str, object] = {
        "id": "test-fa",
        "name": "Test News",
        "type": "rss",
        "url": "https://feed.test/rss",
        "language": "fa",
    }
    values.update(overrides)
    return SourceConfig(**values)  # type: ignore[arg-type]


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Test Feed</title>
    <link>https://feed.test/</link>
    <description>feed</description>
    <item>
      <title>Item &amp; One</title>
      <link>https://Example.test/news/1/?utm_source=x&amp;b=2#frag</link>
      <guid>https://example.test/guid/1</guid>
      <description>&lt;p&gt;Short summary&lt;/p&gt;</description>
      <content:encoded><![CDATA[<p>Full text &amp; more</p>]]></content:encoded>
      <pubDate>Sat, 26 Dec 2026 10:00:00 +0330</pubDate>
    </item>
    <item>
      <title>Only headline</title>
      <link>https://example.test/news/2</link>
      <description></description>
    </item>
    <item>
      <title>No link entry</title>
      <guid isPermaLink="false">not-a-url</guid>
      <description>Skipped</description>
    </item>
  </channel>
</rss>
"""

ATOM_FEED = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Feed</title>
  <id>https://atom.test/</id>
  <updated>2026-12-26T10:00:00Z</updated>
  <entry>
    <title>Atom item</title>
    <link href="https://atom.test/news/1"/>
    <id>https://atom.test/news/1</id>
    <updated>2026-12-26T08:15:00Z</updated>
    <summary>Atom body text</summary>
  </entry>
</feed>
"""

EMPTY_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Empty</title>
<link>https://feed.test/</link><description>none</description></channel></rss>
"""


def test_html_to_text_strips_markup_scripts_and_collapses_space() -> None:
    fragment = "<p>Hello&nbsp;<b>world</b></p><script>evil()</script><p>next</p>"
    assert html_to_text(fragment) == "Hello world next"
    assert html_to_text(None) == ""
    assert html_to_text("   ") == ""


def test_rss_adapter_parses_items_and_picks_longest_text() -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(200, text=SAMPLE_RSS)

    adapter = RSSAdapter(_config(), client=_client(handler))
    items = adapter.fetch_items()
    assert len(items) == 2
    assert len(seen_requests) == 1
    request = seen_requests[0]
    assert str(request.url) == "https://feed.test/rss"
    assert request.headers["user-agent"] == USER_AGENT
    assert "application/rss+xml" in request.headers["accept"]

    first, second = items
    assert first.title == "Item & One"
    assert first.url == "https://Example.test/news/1/?utm_source=x&b=2#frag"
    assert first.text == "Full text & more"
    assert first.published_at == datetime(2026, 12, 26, 6, 30, tzinfo=UTC)
    assert second.title == "Only headline"
    assert second.url == "https://example.test/news/2"
    assert second.text is None
    assert second.published_at is None


def test_rss_adapter_parses_atom_feed() -> None:
    adapter = RSSAdapter(
        _config(), client=_client(lambda request: httpx.Response(200, text=ATOM_FEED))
    )
    (item,) = adapter.fetch_items()
    assert item.title == "Atom item"
    assert item.url == "https://atom.test/news/1"
    assert item.text == "Atom body text"
    assert item.published_at == datetime(2026, 12, 26, 8, 15, tzinfo=UTC)


def test_rss_adapter_url_from_guid_uses_guid_and_falls_back_to_link() -> None:
    feed = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>T</title><link>https://www.khabaronline.ir/</link>
<item><title>One</title>
<link>https://www.khabaronline.ir/tiny/news-2319205</link>
<guid>https://www.khabaronline.ir/news/2319205/some-slug/</guid></item>
<item><title>Two</title>
<link>https://www.khabaronline.ir/news/2222222/fallback</link>
<guid isPermaLink="false">not-a-url</guid></item>
</channel></rss>
"""
    config = _config(
        id="khabaronline-fa",
        url="https://www.khabaronline.ir/feeds/",
        url_from="guid",
    )
    adapter = RSSAdapter(config, client=_client(lambda request: httpx.Response(200, text=feed)))
    items = adapter.fetch_items()
    assert [item.url for item in items] == [
        "https://www.khabaronline.ir/news/2319205/some-slug/",
        "https://www.khabaronline.ir/news/2222222/fallback",
    ]


def test_rss_adapter_resolves_root_relative_links() -> None:
    feed = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>T</title><link>https://feed.test/</link>
<item><title>Relative</title><link>/news/relative</link></item>
</channel></rss>
"""
    adapter = RSSAdapter(_config(), client=_client(lambda request: httpx.Response(200, text=feed)))
    (item,) = adapter.fetch_items()
    assert item.url == "https://feed.test/news/relative"


def test_rss_adapter_returns_empty_list_for_valid_empty_feed() -> None:
    adapter = RSSAdapter(
        _config(), client=_client(lambda request: httpx.Response(200, text=EMPTY_RSS))
    )
    assert adapter.fetch_items() == []


def test_rss_adapter_raises_feed_error_on_http_error() -> None:
    adapter = RSSAdapter(
        _config(), client=_client(lambda request: httpx.Response(503, text="unavailable"))
    )
    with pytest.raises(FeedError, match="HTTP 503"):
        adapter.fetch_items()


def test_rss_adapter_raises_feed_error_on_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    adapter = RSSAdapter(_config(), client=_client(handler))
    with pytest.raises(FeedError, match="fetching feed failed"):
        adapter.fetch_items()


def test_rss_adapter_raises_feed_error_on_non_feed_response() -> None:
    adapter = RSSAdapter(
        _config(),
        client=_client(lambda request: httpx.Response(200, text="<html><body>login</body></html>")),
    )
    with pytest.raises(FeedError, match="not a valid RSS/Atom feed"):
        adapter.fetch_items()


def test_make_http_client_defaults() -> None:
    with make_http_client() as client:
        assert client.follow_redirects is True
        assert client.headers["user-agent"] == USER_AGENT
        assert client.timeout.connect == 25.0
