"""Retry/backoff rules: temporary errors, max attempts, permanent errors."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.statuses import ItemStatus
from app.db.models import Output
from app.pipeline.runner import run_stage_once
from app.pipeline.write import WriteStage
from tests.integration.helpers import NOW, fetch_item, seed_item, seed_source


def test_temporary_error_keeps_status_and_retries_with_backoff(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED)
    ai = FakeAIProvider(fail_times=2, error=RuntimeError("nvidia timeout"))

    first = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW)
    assert first is not None
    assert first.status == ItemStatus.SELECTED
    assert first.attempts == 1
    assert first.error is not None and "nvidia timeout" in first.error
    assert first.retry_scheduled
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.SELECTED
    assert stored.attempts == 1
    assert stored.next_retry_at == NOW + timedelta(seconds=30)
    assert stored.last_error is not None and "nvidia timeout" in stored.last_error
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Output)) == 0

    # Backoff is respected: one second before next_retry_at nothing is claimed.
    assert (
        run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(seconds=29))
        is None
    )

    # Second failure at NOW+30s: attempts 2, next retry 60s later.
    second = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None
    assert second.status == ItemStatus.SELECTED
    assert second.attempts == 2
    stored = fetch_item(session_factory, item.id)
    assert stored.next_retry_at == NOW + timedelta(seconds=30) + timedelta(seconds=60)

    # Third attempt at NOW+90s succeeds: ready, counters reset, one output only.
    third = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(seconds=90))
    assert third is not None
    assert third.error is None
    assert third.status == ItemStatus.READY
    stored = fetch_item(session_factory, item.id)
    assert stored.attempts == 0
    assert stored.next_retry_at is None
    assert stored.last_error is None
    assert len(ai.calls) == 3
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Output)) == 1


def test_three_failures_move_item_to_failed(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED)
    ai = FakeAIProvider(fail_times=99, error=RuntimeError("still down"))

    first = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW)
    assert first is not None and first.status == ItemStatus.SELECTED
    assert fetch_item(session_factory, item.id).next_retry_at == NOW + timedelta(seconds=30)

    second = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(seconds=30))
    assert second is not None and second.status == ItemStatus.SELECTED
    assert second.attempts == 2
    assert fetch_item(session_factory, item.id).next_retry_at == NOW + timedelta(seconds=90)

    third = run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(seconds=90))
    assert third is not None
    assert third.status == ItemStatus.FAILED
    assert third.attempts == 3
    assert third.error is not None and "still down" in third.error
    assert not third.retry_scheduled
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.FAILED
    assert stored.attempts == 3
    assert stored.next_retry_at is None
    assert stored.last_error is not None and "still down" in stored.last_error

    # Failed items are terminal: no later retry picks them up.
    assert (
        run_stage_once(session_factory, WriteStage(), ai=ai, now=NOW + timedelta(hours=5)) is None
    )
    assert len(ai.calls) == 3
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Output)) == 0


def test_permanent_error_marks_failed_immediately(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory, status=ItemStatus.SELECTED)

    # No AI provider configured is a permanent configuration error.
    outcome = run_stage_once(session_factory, WriteStage(), ai=None, now=NOW)
    assert outcome is not None
    assert outcome.status == ItemStatus.FAILED
    assert outcome.attempts == 1
    assert outcome.error is not None and "AI provider" in outcome.error
    assert not outcome.retry_scheduled
    stored = fetch_item(session_factory, item.id)
    assert stored.status == ItemStatus.FAILED
    assert stored.attempts == 1
    assert stored.next_retry_at is None
    assert stored.last_error is not None and "AI provider" in stored.last_error
