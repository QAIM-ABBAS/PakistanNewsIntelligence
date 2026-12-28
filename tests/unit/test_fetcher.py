"""Unit tests for the fetcher loop's per-source scheduling and error tolerance."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.entrypoints import fetcher
from app.pipeline.collection import SourceCollectionOutcome
from app.sources.config import SourceConfig
from app.sources.google_news import GoogleNewsAdapter
from app.sources.playwright import PlaywrightAdapter
from app.sources.rss import RSSAdapter


def _config(source_id: str, interval: int, enabled: bool = True) -> SourceConfig:
    return SourceConfig(
        id=source_id,
        name=source_id.upper(),
        type="rss",
        url=f"https://{source_id}.test/rss",
        language="fa",
        enabled=enabled,
        fetch_interval_seconds=interval,
    )


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def test_fetcher_loop_collects_sources_on_their_own_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    clock = _Clock(start)
    configs = [
        _config("aa", 300),
        _config("bb", 600),
        _config("off", 60, enabled=False),
    ]
    calls: list[tuple[datetime, list[str]]] = []

    def fake_collect(
        session_factory: object,
        due_configs: list[SourceConfig],
        adapter_factory: object,
        *,
        now: datetime | None = None,
        max_age_hours: float | None = None,
        logger: logging.Logger | None = None,
    ) -> list[SourceCollectionOutcome]:
        assert now is not None
        assert max_age_hours == 12.0
        calls.append((now, [config.id for config in due_configs]))
        return [
            SourceCollectionOutcome(source_id=config.id, fetched=1, inserted=1)
            for config in due_configs
        ]

    monkeypatch.setattr(fetcher, "collect_sources", fake_collect)
    fetcher.run_fetcher_loop(
        object(),  # type: ignore[arg-type]
        configs,
        lambda config: None,  # type: ignore[arg-type,return-value]
        poll_seconds=60,
        clock=clock,
        sleep=clock.sleep,
        logger=logging.getLogger("test.fetcher"),
        max_cycles=6,
    )
    # Cycles at t=0,60,120,180,240,300: "aa" and "bb" start due; only "aa" is due at 300s.
    assert calls == [
        (start, ["aa", "bb"]),
        (start + timedelta(seconds=300), ["aa"]),
    ]


def test_fetcher_loop_survives_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    clock = _Clock(start)
    configs = [_config("aa", 60)]
    calls: list[datetime] = []

    def fake_collect(
        session_factory: object,
        due_configs: list[SourceConfig],
        adapter_factory: object,
        *,
        now: datetime | None = None,
        max_age_hours: float | None = None,
        logger: logging.Logger | None = None,
    ) -> list[SourceCollectionOutcome]:
        assert now is not None
        assert max_age_hours is not None
        calls.append(now)
        if len(calls) == 1:
            raise SQLAlchemyError("database unavailable")
        return [SourceCollectionOutcome(source_id=config.id) for config in due_configs]

    monkeypatch.setattr(fetcher, "collect_sources", fake_collect)
    fetcher.run_fetcher_loop(
        object(),  # type: ignore[arg-type]
        configs,
        lambda config: None,  # type: ignore[arg-type,return-value]
        poll_seconds=60,
        clock=clock,
        sleep=clock.sleep,
        logger=logging.getLogger("test.fetcher"),
        max_cycles=3,
    )
    # Failed cycle at t=0 leaves "a" due; it is retried at t=60 and again at t=120.
    assert calls == [
        start,
        start + timedelta(seconds=60),
        start + timedelta(seconds=120),
    ]


def test_adapter_factory_dispatches_rss_google_news_and_playwright() -> None:
    import httpx

    rss_config = _config("aa", 300)
    google_config = SourceConfig(
        id="google-news-en",
        name="Google News",
        type="google_news",
        url="https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en",
        language="en",
        enabled=False,
    )
    playwright_config = SourceConfig(
        id="irna-fa",
        name="IRNA",
        type="playwright",
        url="https://www.irna.ir/search?q=%D9%BE%D8%A7%DA%A9%D8%B3%D8%AA%D8%A7%D9%86",
        language="fa",
        enabled=False,
        listing_link_selector="li.news .desc h3 a",
    )
    with httpx.Client() as client:
        factory = fetcher.make_adapter_factory(client, object())  # type: ignore[arg-type]
        assert isinstance(factory(rss_config), RSSAdapter)
        assert isinstance(factory(google_config), GoogleNewsAdapter)
        assert isinstance(factory(playwright_config), PlaywrightAdapter)
