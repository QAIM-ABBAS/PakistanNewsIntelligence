"""Shared integration-test helpers (test-only database access lives here)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import BodyOrigin, ItemStatus
from app.db.models import Item, Source
from app.db.repositories import Repositories
from app.sources.config import SourceConfig

ROOT = Path(__file__).resolve().parents[2]
TEST_CHANNEL = "test-channel"
TEST_APPROVER = "owner-1"
NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)

TEST_SOURCE = SourceConfig(
    id="fake-fa",
    name="Fake News",
    type="rss",
    url="https://example.test/rss",
    language="fa",
    enabled=True,
    fetch_interval_seconds=300,
    fetch_pages=True,
)


def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    config.attributes["configure_logger"] = False
    return config


def upgrade_head(database_url: str) -> None:
    command.upgrade(alembic_config(database_url), "head")


def seed_source(
    session_factory: sessionmaker[Session], config: SourceConfig = TEST_SOURCE
) -> Source:
    with session_factory() as session, session.begin():
        return Repositories.for_session(session).sources.create(
            id=config.id,
            name=config.name,
            type=config.type,
            url=config.url,
            language=config.language,
            enabled=config.enabled,
            fetch_interval=config.fetch_interval_seconds,
            fetch_pages=config.fetch_pages,
        )


def seed_item(
    session_factory: sessionmaker[Session],
    *,
    source_id: str = TEST_SOURCE.id,
    url: str = "https://example.test/news/1",
    title: str = "خبر آزمایشی پاکستان",
    body: str | None = "متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
    body_origin: BodyOrigin | None = None,
    status: ItemStatus = ItemStatus.NEW,
    language: str = "fa",
    published_at: datetime | None = None,
    fetched_at: datetime | None = None,
    importance: int | None = None,
    category: str | None = None,
    embedding: Sequence[float] | None = None,
    embedding_tag: str | None = None,
    next_retry_at: datetime | None = None,
    config_version_id: int | None = None,
) -> Item:
    origin = body_origin
    if origin is None:
        origin = BodyOrigin.FEED if body else BodyOrigin.NONE
    with session_factory() as session, session.begin():
        item = Repositories.for_session(session).items.create(
            source_id=source_id,
            canonical_url=url,
            title=title,
            language=language,
            body=body,
            body_origin=origin,
            published_at=published_at,
            fetched_at=fetched_at,
            status=status,
            importance=importance,
            category=category,
            embedding=embedding,
            embedding_tag=embedding_tag,
            config_version_id=config_version_id,
        )
        if next_retry_at is not None:
            item.next_retry_at = next_retry_at
            session.flush()
        return item


def fetch_item(session_factory: sessionmaker[Session], item_id: int) -> Item:
    with session_factory() as session:
        item = Repositories.for_session(session).items.get(item_id)
        assert item is not None, f"item {item_id} not found"
        return item
