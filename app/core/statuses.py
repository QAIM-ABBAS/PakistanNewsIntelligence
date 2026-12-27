"""Item statuses, side states and retry rules (see PLAN.md "Status flow")."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum


class ItemStatus(StrEnum):
    # Main flow: every stage moves an item one step down this list.
    NEW = "new"
    EXTRACTED = "extracted"
    DEDUPED = "deduped"
    SELECTED = "selected"
    READY = "ready"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SENDING = "sending"
    PUBLISHED = "published"

    # Side states: an item leaves the main flow and stays there.
    DUPLICATE = "duplicate"
    IRRELEVANT = "irrelevant"
    REJECTED = "rejected"
    FAILED = "failed"


class BodyOrigin(StrEnum):
    FEED = "feed"
    PAGE = "page"
    NONE = "none"


class OutputKind(StrEnum):
    SUMMARY = "summary"
    REPORT = "report"


MAIN_FLOW: tuple[ItemStatus, ...] = (
    ItemStatus.NEW,
    ItemStatus.EXTRACTED,
    ItemStatus.DEDUPED,
    ItemStatus.SELECTED,
    ItemStatus.READY,
    ItemStatus.PENDING_APPROVAL,
    ItemStatus.APPROVED,
    ItemStatus.SENDING,
    ItemStatus.PUBLISHED,
)

SIDE_STATES: tuple[ItemStatus, ...] = (
    ItemStatus.DUPLICATE,
    ItemStatus.IRRELEVANT,
    ItemStatus.REJECTED,
    ItemStatus.FAILED,
)

NEXT_STATUS: dict[ItemStatus, ItemStatus] = dict(zip(MAIN_FLOW, MAIN_FLOW[1:], strict=False))

TERMINAL_STATUSES: frozenset[ItemStatus] = frozenset((ItemStatus.PUBLISHED, *SIDE_STATES))

# On a temporary error the status is kept and attempts is increased.
# After MAX_ATTEMPTS failures the item becomes FAILED.
MAX_ATTEMPTS = 3
RETRY_BACKOFF_BASE_SECONDS = 30


def next_status(current: ItemStatus) -> ItemStatus:
    """Return the next status in the main flow; raise for terminal/side states."""
    try:
        return NEXT_STATUS[current]
    except KeyError:
        raise ValueError(f"{current.value!r} has no next status in the main flow") from None


def is_terminal(status: ItemStatus) -> bool:
    return status in TERMINAL_STATUSES


def backoff_delay(attempts: int) -> timedelta:
    """Delay before the next retry after the given (1-based) failed attempt."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    return timedelta(seconds=RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempts - 1)))
