"""Unit tests for the Phase 6 bot loop, callback handler and submit stage modes."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from app.core.publishing import PublishingMode
from app.entrypoints.bot import (
    build_dispatcher,
    make_decision_handler,
    run_bot_cycle,
    run_bot_loop,
)
from app.pipeline.submit import SubmitStage
from app.publishing.fake import FakeDraftNotifier, FakePublisher


def test_bot_loop_survives_failures_and_stops_after_max_cycles() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def cycle() -> None:
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise RuntimeError("database unavailable")

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    asyncio.run(
        run_bot_loop(
            cycle,
            poll_seconds=5.0,
            sleep=fake_sleep,
            max_cycles=3,
            logger=logging.getLogger("test.bot"),
        )
    )
    assert calls == [1, 2, 3]
    assert sleeps == [5.0, 5.0]


def test_submit_stage_auto_requires_channel_and_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="channel is required"):
        SubmitStage(mode=PublishingMode.AUTO)
    with pytest.raises(ValueError):
        SubmitStage(mode="manual")  # type: ignore[arg-type]
    assert SubmitStage().from_status.value == "ready"


def test_run_bot_cycle_validates_mode_requirements() -> None:
    with pytest.raises(ValueError, match="channel"):
        run_bot_cycle(
            None,  # type: ignore[arg-type]
            publisher=FakePublisher(),
            notifier=FakeDraftNotifier(),
            mode=PublishingMode.APPROVAL,
            channel="  ",
        )
    with pytest.raises(ValueError, match="notifier"):
        run_bot_cycle(
            None,  # type: ignore[arg-type]
            publisher=FakePublisher(),
            notifier=None,
            mode=PublishingMode.APPROVAL,
            channel="test-channel",
        )


def test_build_dispatcher_registers_one_callback_handler() -> None:
    async def handler(callback) -> None:  # pragma: no cover - registration only
        return None

    dispatcher = build_dispatcher(handler)
    assert len(dispatcher.callback_query.handlers) == 1


def test_callback_handler_denies_unauthorized_user_before_database_access() -> None:
    notifier = FakeDraftNotifier()
    handler = make_decision_handler(
        None,  # type: ignore[arg-type]  # unauthorized path never touches the DB
        notifier,
        allowed_user_ids=[101],
        channel="test-channel",
    )
    answers: list[str | None] = []

    async def answer(text: str | None = None, **kwargs) -> None:
        answers.append(text)

    callback = SimpleNamespace(
        data="approve:5",
        from_user=SimpleNamespace(id=999),
        message=SimpleNamespace(chat=SimpleNamespace(id=999), message_id=5),
        answer=answer,
    )
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert answers == ["شما مجاز به این اقدام نیستید."]
    assert notifier.sent == []
    assert notifier.edits == []


def test_callback_handler_does_not_raise_when_answer_callback_fails() -> None:
    async def failing_answer(text: str | None = None, **kwargs) -> None:
        raise RuntimeError("telegram answer failed")

    handler = make_decision_handler(
        None,  # type: ignore[arg-type]  # malformed data never touches the DB
        FakeDraftNotifier(),
        allowed_user_ids=[101],
        channel="test-channel",
    )
    callback = SimpleNamespace(
        data="not-a-decision",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(chat=SimpleNamespace(id=101), message_id=5),
        answer=failing_answer,
    )
    asyncio.run(handler(callback))  # type: ignore[arg-type]
