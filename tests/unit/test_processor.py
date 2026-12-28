"""Unit tests for the processor loop's drain/sleep and error tolerance."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.core.embedding import EmbedProvider
from app.core.statuses import ItemStatus
from app.entrypoints import processor
from app.pipeline.runner import StageOutcome

ROOT = Path(__file__).resolve().parents[2]


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def test_processor_loop_drains_then_sleeps(monkeypatch) -> None:
    start = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    clock = _Clock(start)
    calls: list[datetime] = []
    outcomes: list[StageOutcome | None] = [
        StageOutcome(stage="extract", item_id=1, status=ItemStatus.EXTRACTED),
        StageOutcome(stage="extract", item_id=2, status=ItemStatus.EXTRACTED),
        None,
    ]

    def fake_run(
        session_factory: object,
        stage: object,
        *,
        ai: object = None,
        now: datetime | None = None,
    ):
        assert now is not None
        calls.append(now)
        return outcomes.pop(0) if outcomes else None

    monkeypatch.setattr(processor, "run_stage_once", fake_run)
    processor.run_processor_loop(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        poll_seconds=60,
        clock=clock,
        sleep=clock.sleep,
        logger=logging.getLogger("test.processor"),
        max_cycles=3,
    )
    # Cycle 1 drains two items then sees None; cycles 2 and 3 see None.
    assert calls == [
        start,
        start,
        start,
        start + timedelta(seconds=60),
        start + timedelta(seconds=120),
    ]
    assert clock.now == start + timedelta(seconds=120)


def test_processor_loop_survives_database_errors(monkeypatch) -> None:
    start = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    clock = _Clock(start)
    calls: list[datetime] = []

    def fake_run(
        session_factory: object,
        stage: object,
        *,
        ai: object = None,
        now: datetime | None = None,
    ):
        assert now is not None
        calls.append(now)
        if len(calls) == 1:
            raise SQLAlchemyError("database unavailable")
        return None

    monkeypatch.setattr(processor, "run_stage_once", fake_run)
    processor.run_processor_loop(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        poll_seconds=60,
        clock=clock,
        sleep=clock.sleep,
        logger=logging.getLogger("test.processor"),
        max_cycles=2,
    )
    assert calls == [start, start + timedelta(seconds=60)]


def test_processor_loop_drains_multiple_stages_in_order_and_forwards_ai(monkeypatch) -> None:
    start = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    first_stage = object()
    second_stage = object()
    provider = object()
    seen: list[tuple[object, object, datetime]] = []

    def fake_run(
        session_factory: object,
        stage: object,
        *,
        ai: object = None,
        now: datetime | None = None,
    ):
        assert now is not None
        seen.append((stage, ai, now))
        return None

    monkeypatch.setattr(processor, "run_stage_once", fake_run)
    processor.run_processor_loop(
        object(),  # type: ignore[arg-type]
        [first_stage, second_stage],  # type: ignore[list-item]
        ai=provider,  # type: ignore[arg-type]
        clock=lambda: start,
        sleep=lambda seconds: None,
        logger=logging.getLogger("test.processor"),
        max_cycles=1,
    )
    assert seen == [(first_stage, provider, start), (second_stage, provider, start)]


def test_processor_main_fails_fast_when_voyage_key_missing(monkeypatch) -> None:
    fake_settings = SimpleNamespace(
        log_level="INFO",
        filters_config_path=ROOT / "config" / "filters.yaml",
        nvidia_api_key="nvidia-key",
        voyage_api_key=None,
        embed_provider=EmbedProvider.VOYAGE,
    )
    monkeypatch.setattr(processor, "Settings", lambda: fake_settings)
    with pytest.raises(SystemExit, match="VOYAGE_API_KEY"):
        processor.main()


def test_processor_main_fails_fast_when_nvidia_chat_key_missing(monkeypatch) -> None:
    fake_settings = SimpleNamespace(
        log_level="INFO",
        filters_config_path=ROOT / "config" / "filters.yaml",
        nvidia_api_key=None,
        voyage_api_key="voyage-key",
        embed_provider=EmbedProvider.VOYAGE,
    )
    monkeypatch.setattr(processor, "Settings", lambda: fake_settings)
    with pytest.raises(SystemExit, match="NVIDIA_API_KEY"):
        processor.main()
