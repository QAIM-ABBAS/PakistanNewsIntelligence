"""Repository, constraint and locking behaviour against real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import BodyOrigin, ItemStatus
from app.db.models import Item, Output, Source
from app.db.repositories import Repositories
from tests.integration.helpers import NOW, TEST_SOURCE, seed_item, seed_source


def test_source_and_item_roundtrip(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, TEST_SOURCE)
    published_at = NOW - timedelta(hours=1)
    item = seed_item(
        session_factory,
        title="خبر ذخیره‌شده",
        body="متن خبر",
        published_at=published_at,
        fetched_at=NOW,
        importance=4,
        category="security",
        embedding=[0.5, -0.25, 0.125],
    )
    with session_factory() as session:
        repos = Repositories.for_session(session)
        loaded = repos.items.get(item.id)
        assert loaded is not None
        assert loaded.source_id == TEST_SOURCE.id
        assert loaded.canonical_url == "https://example.test/news/1"
        assert loaded.title == "خبر ذخیره‌شده"
        assert loaded.body == "متن خبر"
        assert loaded.body_origin == BodyOrigin.FEED
        assert loaded.language == "fa"
        assert loaded.status == ItemStatus.NEW
        assert loaded.published_at == published_at
        assert loaded.published_at.tzinfo is not None
        assert loaded.fetched_at == NOW
        assert loaded.fetched_at.tzinfo is not None
        assert loaded.importance == 4
        assert loaded.category == "security"
        assert loaded.embedding == pytest.approx([0.5, -0.25, 0.125])
        assert loaded.attempts == 0
        assert loaded.next_retry_at is None
        assert loaded.duplicate_of is None
        assert repos.items.get_by_url("https://example.test/news/1") is loaded

        source = repos.sources.get(TEST_SOURCE.id)
        assert source is not None
        assert source.name == TEST_SOURCE.name
        assert source.type == "rss"
        assert source.url == TEST_SOURCE.url
        assert source.enabled is True
        assert source.fetch_pages is True
        assert source.fetch_interval == 300
        assert [s.id for s in repos.sources.list_all()] == [TEST_SOURCE.id]


def test_headline_only_item_defaults_to_body_origin_none(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, body=None)
    with session_factory() as session:
        loaded = Repositories.for_session(session).items.get(item.id)
        assert loaded is not None
        assert loaded.body is None
        assert loaded.body_origin == BodyOrigin.NONE


def test_canonical_url_is_unique(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    seed_item(session_factory, url="https://example.test/news/1")
    with pytest.raises(IntegrityError):
        seed_item(session_factory, url="https://example.test/news/1", title="duplicate")
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 1


def test_sources_primary_key_is_unique(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    with pytest.raises(IntegrityError):
        seed_source(session_factory)
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Source)) == 1


def test_importance_must_be_between_1_and_5(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    with pytest.raises(IntegrityError):
        seed_item(session_factory, url="https://example.test/news/high", importance=6)
    with pytest.raises(IntegrityError):
        seed_item(session_factory, url="https://example.test/news/low", importance=0)
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 0


def test_output_is_unique_per_item_kind_and_language(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory)
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        first = repos.outputs.create(
            item_id=item.id,
            title_text="عنوان",
            body_text="خلاصه",
            model="fake-model",
            prompt_version="fake-summary-v1",
        )
        assert first.kind.value == "summary"
        assert first.language == "fa"
    with pytest.raises(IntegrityError):
        with session_factory() as session, session.begin():
            Repositories.for_session(session).outputs.create(
                item_id=item.id,
                title_text="عنوان دیگر",
                body_text=None,
                model="fake-model",
                prompt_version="fake-summary-v1",
            )
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Output)) == 1


def test_claim_next_for_update_skips_locked_rows(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    first = seed_item(session_factory, url="https://example.test/news/1")
    second = seed_item(session_factory, url="https://example.test/news/2")

    with session_factory() as session_one:
        repos_one = Repositories.for_session(session_one)
        claimed_one = repos_one.items.claim_next_for_update(ItemStatus.NEW, now=NOW)
        assert claimed_one is not None
        assert claimed_one.id == first.id

        # While session_one holds the row lock, a second worker skips it.
        with session_factory() as session_two:
            repos_two = Repositories.for_session(session_two)
            claimed_two = repos_two.items.claim_next_for_update(ItemStatus.NEW, now=NOW)
            assert claimed_two is not None
            assert claimed_two.id == second.id

            # A third worker sees no free row at all.
            with session_factory() as session_three:
                repos_three = Repositories.for_session(session_three)
                assert repos_three.items.claim_next_for_update(ItemStatus.NEW, now=NOW) is None
        session_one.rollback()  # release the lock on the first row

    # Once released, the first row is claimable again.
    with session_factory() as session_four:
        claimed_again = Repositories.for_session(session_four).items.claim_next_for_update(
            ItemStatus.NEW, now=NOW
        )
        assert claimed_again is not None
        assert claimed_again.id == first.id


def test_claim_respects_next_retry_at_and_status(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    waiting = seed_item(session_factory, url="https://example.test/news/1", next_retry_at=NOW)
    other_status = seed_item(
        session_factory,
        url="https://example.test/news/2",
        status=ItemStatus.EXTRACTED,
    )
    assert other_status.status == ItemStatus.EXTRACTED

    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert (
            repos.items.claim_next_for_update(ItemStatus.NEW, now=NOW - timedelta(seconds=1))
            is None
        )
    with session_factory() as session:
        repos = Repositories.for_session(session)
        claimed = repos.items.claim_next_for_update(ItemStatus.NEW, now=NOW)
        assert claimed is not None
        assert claimed.id == waiting.id
        # Another worker sees the row locked (and the extracted item is not NEW).
        with session_factory() as other_session:
            other_repos = Repositories.for_session(other_session)
            assert other_repos.items.claim_next_for_update(ItemStatus.NEW, now=NOW) is None


def test_transition_and_failure_counters(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED)
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        loaded = repos.items.get(item.id)
        assert loaded is not None
        repos.items.record_failure(loaded, "first failure", now=NOW)
        assert loaded.status == ItemStatus.SELECTED
        assert loaded.attempts == 1
        assert loaded.next_retry_at == NOW + timedelta(seconds=30)
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        loaded = repos.items.get(item.id)
        assert loaded is not None
        repos.items.record_failure(loaded, "second failure", now=NOW, permanent=True)
        assert loaded.status == ItemStatus.FAILED
        assert loaded.attempts == 2
        assert loaded.next_retry_at is None
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        loaded = repos.items.get(item.id)
        assert loaded is not None
        repos.items.transition(loaded, ItemStatus.READY)
        assert loaded.status == ItemStatus.READY
        assert loaded.attempts == 0
        assert loaded.next_retry_at is None
        assert loaded.last_error is None
