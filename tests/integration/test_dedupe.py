"""Phase 4 dedupe stage against real PostgreSQL: URL, title and embeddings over 72h."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.filters import DedupeSettings
from app.core.statuses import ItemStatus
from app.pipeline.dedupe import DedupeStage, embedding_text
from app.pipeline.runner import run_stage_once
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source
from tests.phase4_support import DIMENSION, concept_embedding, load_labelled_set


def _pair(key: str) -> dict:
    for pair in load_labelled_set()["duplicate_pairs"]:
        if pair["key"] == key:
            return pair
    raise AssertionError(f"pair {key!r} missing from fixture")


def test_embedding_text_includes_title_and_truncated_body() -> None:
    assert embedding_text("Title", "Body text", max_chars=4) == "Title\nBody"
    assert embedding_text("  Title  here ", None, max_chars=100) == "Title here"
    assert embedding_text("Title", "   ", max_chars=100) == "Title"


def test_url_match_marks_duplicate(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    original = seed_item(
        session_factory,
        url="https://example.test/phase4/url-1",
        title="Original story about the economy",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    duplicate = seed_item(
        session_factory,
        url="https://example.test/phase4/url-1/?utm_source=rss&utm_campaign=daily",
        title="Completely different headline words",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )

    # URL match happens before any embedding call, so no AI provider is needed.
    outcome = run_stage_once(session_factory, DedupeStage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DUPLICATE
    stored = fetch_item(session_factory, duplicate.id)
    assert stored.status == ItemStatus.DUPLICATE
    assert stored.duplicate_of == original.id


def test_title_similarity_marks_duplicate(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    original = seed_item(
        session_factory,
        url="https://example.test/phase4/title-1",
        title="پاکستان و ایران توافق تجاری امضا کردند",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    duplicate = seed_item(
        session_factory,
        url="https://example.test/phase4/title-2",
        title="پاکستان و ایران توافقنامه تجاری امضا کردند",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )

    outcome = run_stage_once(session_factory, DedupeStage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DUPLICATE
    stored = fetch_item(session_factory, duplicate.id)
    assert stored.status == ItemStatus.DUPLICATE
    assert stored.duplicate_of == original.id


def test_title_threshold_comes_from_settings(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    seed_item(
        session_factory,
        url="https://example.test/phase4/threshold-1",
        title="one two three four",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=[1.0, 0.0],
    )
    second = seed_item(
        session_factory,
        url="https://example.test/phase4/threshold-2",
        title="one two three five",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
        embedding=[0.0, 1.0],
    )

    strict = DedupeSettings(title_similarity_threshold=0.99)
    outcome = run_stage_once(session_factory, DedupeStage(strict), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DEDUPED
    assert fetch_item(session_factory, second.id).duplicate_of is None


def test_cross_language_embedding_match_marks_duplicate(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    pair = _pair("dup-embed-fa-en-1")
    first, second = pair["first"], pair["second"]
    original = seed_item(
        session_factory,
        url=first["url"],
        title=first["title"],
        body=first["body"],
        language=first["language"],
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=concept_embedding(f"{first['title']}\n{first['body']}"),
    )
    duplicate = seed_item(
        session_factory,
        url=second["url"],
        title=second["title"],
        body=second["body"],
        language=second["language"],
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(embed_handler=concept_embedding)

    outcome = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DUPLICATE
    assert outcome.error is None
    stored = fetch_item(session_factory, duplicate.id)
    assert stored.duplicate_of == original.id
    assert stored.embedding == concept_embedding(f"{second['title']}\n{second['body']}")
    assert ai.embed_calls == [[f"{second['title']}\n{second['body']}"]]


def test_unrelated_item_becomes_deduped_and_keeps_embedding(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    pair = _pair("control-cross-language-1")
    first, second = pair["first"], pair["second"]
    seed_item(
        session_factory,
        url=first["url"],
        title=first["title"],
        body=first["body"],
        language=first["language"],
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=concept_embedding(f"{first['title']}\n{first['body']}"),
    )
    item = seed_item(
        session_factory,
        url=second["url"],
        title=second["title"],
        body=second["body"],
        language=second["language"],
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(embed_handler=concept_embedding)

    outcome = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DEDUPED
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.DEDUPED
    assert stored.duplicate_of is None
    assert stored.embedding == concept_embedding(f"{second['title']}\n{second['body']}")
    assert stored.attempts == 0


def test_embedding_is_stored_even_with_no_candidates(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/solo",
        title="Pakistan news",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider()
    outcome = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DEDUPED
    stored = fetch_item(session_factory, item.id)
    assert stored.embedding is not None
    assert len(stored.embedding) == 64
    assert len(ai.embed_calls) == 1


def test_items_older_than_window_are_ignored(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    settings = DedupeSettings()
    seed_item(
        session_factory,
        url="https://example.test/phase4/old",
        title="Same title for old item",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW - timedelta(hours=settings.window_hours, seconds=1),
    )
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/new",
        title="Same title for old item",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
        embedding=[1.0, 0.0],
    )
    outcome = run_stage_once(
        session_factory,
        DedupeStage(settings),
        ai=FakeAIProvider(embed_handler=lambda text: [0.5, 0.5]),
        now=NOW,
    )
    assert outcome is not None
    assert outcome.status == ItemStatus.DEDUPED
    assert fetch_item(session_factory, item.id).duplicate_of is None


def test_window_boundary_is_inclusive(session_factory: sessionmaker[Session]) -> None:
    seed_source(session_factory)
    settings = DedupeSettings()
    original = seed_item(
        session_factory,
        url="https://example.test/phase4/boundary-old",
        title="Boundary duplicate title",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW - timedelta(hours=settings.window_hours),
    )
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/boundary-new",
        title="Boundary duplicate title",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(session_factory, DedupeStage(settings), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DUPLICATE
    assert fetch_item(session_factory, item.id).duplicate_of == original.id


def test_existing_duplicates_are_not_candidates(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    original = seed_item(
        session_factory,
        url="https://example.test/phase4/orig",
        title="Original unique headline",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=[1.0, 0.0],
    )
    duplicate = seed_item(
        session_factory,
        url="https://example.test/phase4/dup",
        title="Different duplicate headline",
        status=ItemStatus.DUPLICATE,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        from app.db.repositories import Repositories

        stored_dup = Repositories.for_session(session).items.get(duplicate.id)
        assert stored_dup is not None
        stored_dup.duplicate_of = original.id
        session.flush()

    seed_item(
        session_factory,
        url="https://example.test/phase4/new",
        title="Different duplicate headline",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(
        session_factory,
        DedupeStage(),
        ai=FakeAIProvider(embed_handler=concept_embedding),
        now=NOW,
    )
    assert outcome is not None
    # The prior duplicate is skipped as a candidate, so the new item is deduped
    # rather than linked to the already-duplicate row.
    assert outcome.status == ItemStatus.DEDUPED
    assert fetch_item(session_factory, outcome.item_id).duplicate_of is None


def test_missing_ai_provider_marks_failed_permanently(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/no-ai",
        title="Story needing embedding",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(session_factory, DedupeStage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.FAILED
    assert outcome.attempts == 1
    assert outcome.error is not None and "AI provider" in outcome.error
    assert fetch_item(session_factory, item.id).status == ItemStatus.FAILED


def test_embedding_provider_error_retries_then_succeeds(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/retry",
        title="Retry story",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(embed_error=RuntimeError("embedding endpoint down"))

    first = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.EXTRACTED
    assert first.attempts == 1
    assert first.error is not None and "embedding endpoint down" in first.error
    stored = fetch_item(session_factory, item.id)
    assert stored.next_retry_at == NOW + timedelta(seconds=30)

    assert (
        run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW + timedelta(seconds=29))
        is None
    )

    ai.embed_error = None
    second = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None
    assert second.status == ItemStatus.DEDUPED
    assert second.error is None
    stored = fetch_item(session_factory, item.id)
    assert stored.attempts == 0
    assert stored.next_retry_at is None
    assert stored.embedding is not None


def test_invalid_embedding_response_fails_after_three_attempts(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/bad-vector",
        title="Bad embedding story",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    ai = FakeAIProvider(embed_handler=lambda text: [])
    first = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW)
    assert first is not None and first.status == ItemStatus.EXTRACTED
    second = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None and second.attempts == 2
    third = run_stage_once(session_factory, DedupeStage(), ai=ai, now=NOW + timedelta(seconds=90))
    assert third is not None
    assert third.status == ItemStatus.FAILED
    assert third.attempts == 3
    assert third.error is not None and "embedding" in third.error
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.FAILED
    assert stored.embedding is None


def test_embedding_dimension_mismatch_candidate_is_skipped(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    seed_item(
        session_factory,
        url="https://example.test/phase4/dim-old",
        title="Old different story",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=[1.0, 0.0, 0.0],
    )
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/dim-new",
        title="Another different story",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    outcome = run_stage_once(
        session_factory,
        DedupeStage(),
        ai=FakeAIProvider(embed_handler=concept_embedding),
        now=NOW,
    )
    assert outcome is not None
    assert outcome.status == ItemStatus.DEDUPED
    stored = fetch_item(session_factory, item.id)
    assert len(stored.embedding or []) == DIMENSION


def test_existing_item_embedding_is_reused_without_ai(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    original = seed_item(
        session_factory,
        url="https://example.test/phase4/pre-old",
        title="First headline about economy",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        embedding=[1.0, 0.0, 0.0],
    )
    item = seed_item(
        session_factory,
        url="https://example.test/phase4/pre-new",
        title="Different headline about trade",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
        embedding=[0.99, 0.01, 0.0],
    )
    outcome = run_stage_once(session_factory, DedupeStage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.DUPLICATE
    assert fetch_item(session_factory, item.id).duplicate_of == original.id
