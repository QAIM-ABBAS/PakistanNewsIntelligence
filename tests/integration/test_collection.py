"""Integration tests for collection: saving items, URL normalization, isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import BodyOrigin, ItemStatus
from app.db.models import Item, Source
from app.db.repositories import Repositories
from app.pipeline.collection import collect_source, collect_sources, sync_sources
from app.sources.base import RawItem
from app.sources.config import SourceConfig
from app.sources.fake import FakeSource
from app.sources.rss import RSSAdapter
from tests.integration.helpers import NOW, seed_item, seed_source

GOOD_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Good News</title>
    <link>https://good.test/</link>
    <description>test feed</description>
    <item>
      <title>خبر خوب</title>
      <link>https://Good.test/news/1/?utm_source=feed&amp;b=2#top</link>
      <guid>https://good.test/guid/1</guid>
      <description>&lt;p&gt;خلاصه کوتاه&lt;/p&gt;</description>
      <content:encoded><![CDATA[<p>متن کامل خبر اول</p>]]></content:encoded>
      <pubDate>Sun, 27 Dec 2026 08:00:00 +0330</pubDate>
    </item>
    <item>
      <title>Headline only</title>
      <link>https://good.test/news/2</link>
      <guid>https://good.test/guid/2</guid>
      <description></description>
    </item>
  </channel>
</rss>
"""

GOOD_CONFIG = SourceConfig(
    id="good-fa",
    name="Good News",
    type="rss",
    url="https://good.test/rss",
    language="fa",
    enabled=True,
    fetch_interval_seconds=300,
    fetch_pages=True,
)

BROKEN_CONFIG = SourceConfig(
    id="broken-fa",
    name="Broken News",
    type="rss",
    url="https://broken.test/rss",
    language="fa",
    enabled=True,
    fetch_interval_seconds=300,
    fetch_pages=False,
)


def test_collect_sources_saves_items_and_isolates_broken_source(
    session_factory: sessionmaker[Session],
) -> None:
    feeds = {"good.test": GOOD_RSS}

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "good.test":
            return httpx.Response(200, text=feeds[host])
        if host == "broken.test":
            return httpx.Response(500, text="feed server error")
        raise AssertionError(f"unexpected host {host}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        outcomes = collect_sources(
            session_factory,
            [GOOD_CONFIG, BROKEN_CONFIG],
            lambda config: RSSAdapter(config, client=client),
            now=NOW,
        )

    good, broken = outcomes
    assert good.source_id == "good-fa"
    assert (good.fetched, good.inserted, good.duplicates, good.skipped) == (2, 2, 0, 0)
    assert good.error is None
    assert broken.source_id == "broken-fa"
    assert broken.error is not None and "HTTP 500" in broken.error
    assert broken.inserted == 0

    with session_factory() as session:
        repos = Repositories.for_session(session)
        good_source = repos.sources.get("good-fa")
        assert good_source is not None
        assert good_source.name == "Good News"
        assert good_source.url == "https://good.test/rss"
        assert good_source.enabled is True
        assert good_source.fetch_interval == 300
        assert good_source.last_success_at == NOW
        assert good_source.last_error is None

        broken_source = repos.sources.get("broken-fa")
        assert broken_source is not None
        assert broken_source.last_success_at is None
        assert broken_source.last_error is not None
        assert "HTTP 500" in broken_source.last_error

        items = list(session.scalars(select(Item).order_by(Item.id)))
        assert len(items) == 2
        first, second = items
        assert first.source_id == "good-fa"
        assert first.canonical_url == "https://good.test/news/1?b=2"
        assert first.title == "خبر خوب"
        assert first.body == "متن کامل خبر اول"
        assert first.body_origin == BodyOrigin.FEED
        assert first.language == "fa"
        assert first.status == ItemStatus.NEW
        assert first.published_at == datetime(2026, 12, 27, 4, 30, tzinfo=UTC)
        assert first.fetched_at == NOW
        assert first.attempts == 0
        assert first.last_error is None

        assert second.source_id == "good-fa"
        assert second.canonical_url == "https://good.test/news/2"
        assert second.title == "Headline only"
        assert second.body is None
        assert second.body_origin == BodyOrigin.NONE
        assert second.published_at is None
        assert second.fetched_at == NOW

    # Running again creates no duplicate rows and keeps the original fetched_at.
    later = NOW + timedelta(minutes=5)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        outcomes_again = collect_sources(
            session_factory,
            [GOOD_CONFIG, BROKEN_CONFIG],
            lambda config: RSSAdapter(config, client=client),
            now=later,
        )
    good_again, broken_again = outcomes_again
    assert (good_again.fetched, good_again.inserted, good_again.duplicates) == (2, 0, 2)
    assert good_again.error is None
    assert broken_again.error is not None and "HTTP 500" in broken_again.error

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 2
        first = session.scalars(select(Item).order_by(Item.id)).first()
        assert first is not None
        assert first.fetched_at == NOW
        good_source = Repositories.for_session(session).sources.get("good-fa")
        assert good_source is not None and good_source.last_success_at == later


def test_collect_skips_items_older_than_max_age_and_honours_override(
    session_factory: sessionmaker[Session],
) -> None:
    config = SourceConfig(
        id="age-test",
        name="Age Test",
        type="rss",
        url="https://age.test/rss",
        language="en",
        enabled=True,
    )
    raw_items = [
        RawItem(
            url="https://age.test/old",
            title="Too old",
            published_at=NOW - timedelta(hours=12, seconds=1),
        ),
        RawItem(
            url="https://age.test/boundary",
            title="Exactly twelve hours",
            published_at=NOW - timedelta(hours=12),
        ),
        RawItem(
            url="https://age.test/fresh",
            title="Fresh",
            published_at=NOW - timedelta(hours=1),
        ),
        RawItem(url="https://age.test/undated", title="Undated"),
    ]
    outcome = collect_source(session_factory, config, FakeSource(config, raw_items), now=NOW)
    assert outcome.error is None
    assert (outcome.fetched, outcome.inserted, outcome.skipped) == (4, 3, 1)
    with session_factory() as session:
        urls = list(session.scalars(select(Item.canonical_url).order_by(Item.id)))
        assert urls == [
            "https://age.test/boundary",
            "https://age.test/fresh",
            "https://age.test/undated",
        ]

    override_config = config.model_copy(update={"id": "age-override"})
    override_item = RawItem(
        url="https://age.test/old-but-allowed",
        title="Allowed with a longer max age",
        published_at=NOW - timedelta(hours=12, minutes=30),
    )
    override = collect_source(
        session_factory,
        override_config,
        FakeSource(override_config, [override_item]),
        now=NOW,
        max_age_hours=13,
    )
    assert override.error is None
    assert (override.fetched, override.inserted, override.skipped) == (1, 1, 0)


def test_collect_uses_guid_url_for_khabar_online(
    session_factory: sessionmaker[Session],
) -> None:
    config = SourceConfig(
        id="khabaronline-fa",
        name="Khabar Online",
        type="rss",
        url="https://www.khabaronline.ir/feeds/",
        language="fa",
        enabled=True,
        fetch_pages=True,
        url_from="guid",
    )
    feed = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Khabar Online</title>
<link>https://www.khabaronline.ir/</link>
<item>
  <title>خبر خبرآنلاین</title>
  <link>https://www.khabaronline.ir/tiny/news-2319205</link>
  <guid>https://www.khabaronline.ir/news/2319205/some-slug/</guid>
  <description>خلاصه</description>
</item>
</channel></rss>
"""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=feed))
    with httpx.Client(transport=transport) as client:
        outcome = collect_source(
            session_factory,
            config,
            RSSAdapter(config, client=client),
            now=NOW,
        )
    assert outcome.error is None
    assert outcome.inserted == 1
    with session_factory() as session:
        item = session.scalars(select(Item)).one()
        assert item.canonical_url == "https://www.khabaronline.ir/news/2319205/some-slug"
        assert item.source_id == "khabaronline-fa"


def test_collect_skips_invalid_items_and_existing_duplicates(
    session_factory: sessionmaker[Session],
) -> None:
    config_a = SourceConfig(
        id="source-a",
        name="Source A",
        type="rss",
        url="https://a.test/rss",
        language="fa",
        enabled=True,
    )
    config_b = SourceConfig(
        id="source-b",
        name="Source B",
        type="rss",
        url="https://b.test/rss",
        language="en",
        enabled=True,
    )
    seed_source(session_factory, config_a)
    original = seed_item(
        session_factory,
        source_id="source-a",
        url="https://example.test/news/1",
        title="Original title",
        body="Original body",
        language="fa",
    )
    raw_items = [
        RawItem(
            url="https://example.test/news/1/?utm_source=x#frag",
            title="Duplicate from another source",
            text="Other body",
        ),
        RawItem(url="https://example.test/news/2", title="  New   item  ", text="New body"),
        RawItem(
            url="https://example.test/news/3",
            title="Headline only",
            text=None,
            published_at=datetime(2026, 12, 27, 8, 0),
        ),
        RawItem(
            url="https://example.test/news/old",
            title="Old news",
            text="Old body",
            published_at=datetime(2026, 12, 26, 20, 59),
        ),
        RawItem(url="https://example.test/news/2/?utm_medium=y", title="Batch duplicate"),
        RawItem(url="ftp://bad.test/news/4", title="Bad URL"),
        RawItem(url="https://example.test/news/5", title="   "),
    ]
    source = FakeSource(config_b, raw_items)
    outcome = collect_source(session_factory, config_b, source, now=NOW)
    assert outcome.error is None
    assert outcome.fetched == 7
    assert outcome.inserted == 2
    assert outcome.duplicates == 2
    assert outcome.skipped == 3
    assert source.fetch_calls == 1

    with session_factory() as session:
        items = list(session.scalars(select(Item).order_by(Item.id)))
        assert len(items) == 3
        stored_original = items[0]
        assert stored_original.id == original.id
        assert stored_original.source_id == "source-a"
        assert stored_original.title == "Original title"
        assert stored_original.body == "Original body"

        new_item, headline = items[1], items[2]
        assert new_item.canonical_url == "https://example.test/news/2"
        assert new_item.title == "New item"
        assert new_item.body == "New body"
        assert new_item.body_origin == BodyOrigin.FEED
        assert new_item.language == "en"
        assert new_item.source_id == "source-b"
        assert new_item.fetched_at == NOW

        assert headline.canonical_url == "https://example.test/news/3"
        assert headline.body is None
        assert headline.body_origin == BodyOrigin.NONE
        assert headline.published_at == datetime(2026, 12, 27, 8, 0, tzinfo=UTC)

        source_b = Repositories.for_session(session).sources.get("source-b")
        assert source_b is not None
        assert source_b.last_success_at == NOW
        assert source_b.last_error is None


def test_adapter_factory_failure_is_isolated_and_disabled_sources_are_skipped(
    session_factory: sessionmaker[Session],
) -> None:
    good_config = SourceConfig(
        id="good-fa",
        name="Good News",
        type="rss",
        url="https://good.test/rss",
        language="fa",
        enabled=True,
    )
    broken_config = SourceConfig(
        id="broken-fa",
        name="Broken News",
        type="rss",
        url="https://broken.test/rss",
        language="fa",
        enabled=True,
    )
    disabled_config = SourceConfig(
        id="off-fa",
        name="Disabled News",
        type="rss",
        url="https://off.test/rss",
        language="fa",
        enabled=False,
    )

    def factory(config: SourceConfig) -> FakeSource:
        if config.id == "broken-fa":
            raise RuntimeError("adapter init failed")
        if config.id == "off-fa":
            raise AssertionError("disabled source must not be collected")
        return FakeSource(
            config,
            [RawItem(url="https://example.test/good/1", title="Good item", text="Good body")],
        )

    outcomes = collect_sources(
        session_factory,
        [good_config, broken_config, disabled_config],
        factory,
        now=NOW,
    )
    assert [outcome.source_id for outcome in outcomes] == ["good-fa", "broken-fa"]
    good, broken = outcomes
    assert good.error is None
    assert good.inserted == 1
    assert broken.error is not None and "adapter init failed" in broken.error

    with session_factory() as session:
        repos = Repositories.for_session(session)
        broken_source = repos.sources.get("broken-fa")
        assert broken_source is not None
        assert broken_source.last_success_at is None
        assert broken_source.last_error is not None
        assert "adapter init failed" in broken_source.last_error

        disabled_source = repos.sources.get("off-fa")
        assert disabled_source is not None
        assert disabled_source.enabled is False
        assert disabled_source.last_success_at is None
        assert disabled_source.last_error is None

        items = list(session.scalars(select(Item)))
        assert len(items) == 1
        assert items[0].title == "Good item"


def test_sync_sources_updates_existing_source_metadata(
    session_factory: sessionmaker[Session],
) -> None:
    sync_sources(session_factory, [GOOD_CONFIG])
    updated = GOOD_CONFIG.model_copy(
        update={"name": "Renamed News", "enabled": False, "fetch_interval_seconds": 900}
    )
    sync_sources(session_factory, [updated])
    with session_factory() as session:
        source = session.get(Source, "good-fa")
        assert source is not None
        assert source.name == "Renamed News"
        assert source.enabled is False
        assert source.fetch_interval == 900
        assert session.scalar(select(func.count()).select_from(Source)) == 1


def test_collect_playwright_source_stores_article_body_as_page(
    session_factory: sessionmaker[Session],
) -> None:
    config = SourceConfig(
        id="playwright-fa",
        name="Playwright News",
        type="playwright",
        url="https://pw.test/search?q=test",
        language="fa",
        enabled=True,
        fetch_pages=False,
        listing_link_selector="li a",
    )
    raw_items = [
        RawItem(
            url="https://pw.test/news/1",
            title="خبر پلی‌رایت",
            text="متن کامل مقاله از صفحه خبر",
            published_at=datetime(2026, 12, 27, 8, 0, tzinfo=UTC),
        )
    ]
    outcome = collect_source(
        session_factory,
        config,
        FakeSource(config, raw_items),
        now=NOW,
    )
    assert outcome.error is None
    assert (outcome.fetched, outcome.inserted, outcome.skipped) == (1, 1, 0)
    with session_factory() as session:
        item = session.scalars(select(Item)).one()
        assert item.canonical_url == "https://pw.test/news/1"
        assert item.title == "خبر پلی‌رایت"
        assert item.body == "متن کامل مقاله از صفحه خبر"
        assert item.body_origin == BodyOrigin.PAGE
        assert item.published_at == datetime(2026, 12, 27, 8, 0, tzinfo=UTC)
        assert item.status == ItemStatus.NEW
        source = Repositories.for_session(session).sources.get(config.id)
        assert source is not None
        assert source.type == "playwright"
        assert source.fetch_pages is False
        assert source.last_success_at == NOW
