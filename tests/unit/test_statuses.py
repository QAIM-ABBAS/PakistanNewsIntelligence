"""Unit tests for status definitions and retry constants (no database)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.statuses import (
    MAIN_FLOW,
    MAX_ATTEMPTS,
    NEXT_STATUS,
    SIDE_STATES,
    TERMINAL_STATUSES,
    BodyOrigin,
    ItemStatus,
    OutputKind,
    backoff_delay,
    is_terminal,
    next_status,
)


def test_main_flow_order_matches_plan() -> None:
    assert [status.value for status in MAIN_FLOW] == [
        "new",
        "extracted",
        "deduped",
        "selected",
        "ready",
        "pending_approval",
        "approved",
        "sending",
        "published",
    ]


def test_side_states_and_enums() -> None:
    assert [status.value for status in SIDE_STATES] == [
        "duplicate",
        "irrelevant",
        "rejected",
        "failed",
    ]
    assert set(MAIN_FLOW).isdisjoint(SIDE_STATES)
    assert [origin.value for origin in BodyOrigin] == ["feed", "page", "none"]
    assert [kind.value for kind in OutputKind] == ["summary", "report"]


def test_next_status_follows_main_flow() -> None:
    for current, expected in zip(MAIN_FLOW, MAIN_FLOW[1:], strict=False):
        assert NEXT_STATUS[current] == expected
        assert next_status(current) == expected
    assert next_status(MAIN_FLOW[0]) == ItemStatus.EXTRACTED


def test_published_and_side_states_are_terminal() -> None:
    assert TERMINAL_STATUSES == frozenset((ItemStatus.PUBLISHED, *SIDE_STATES))
    for status in (ItemStatus.PUBLISHED, *SIDE_STATES):
        assert is_terminal(status)
        with pytest.raises(ValueError, match="no next status"):
            next_status(status)
    for status in MAIN_FLOW[:-1]:
        assert not is_terminal(status)


def test_retry_rules() -> None:
    assert MAX_ATTEMPTS == 3
    assert backoff_delay(1) == timedelta(seconds=30)
    assert backoff_delay(2) == timedelta(seconds=60)
    assert backoff_delay(3) == timedelta(seconds=120)
    with pytest.raises(ValueError):
        backoff_delay(0)
