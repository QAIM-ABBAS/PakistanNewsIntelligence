"""Shared stage primitives: context, errors and the Stage contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from app.ai.base import AIProvider
from app.core.runtime_config import RuntimeConfig
from app.core.statuses import ItemStatus
from app.db.models import Item, utcnow
from app.db.repositories import Repositories
from app.publishing.base import Publisher


class StageError(Exception):
    """Base class for errors raised by stages."""


class PermanentError(StageError):
    """Retrying cannot help; the item is marked failed immediately."""


class DeferredError(StageError):
    """The item cannot run now (e.g. daily spend cap); retry after `retry_at`.

    The status and attempt counter are kept; the runner sets next_retry_at.
    """

    def __init__(self, message: str, *, retry_at: datetime) -> None:
        super().__init__(message)
        self.retry_at = retry_at


def describe_error(exc: BaseException) -> str:
    """Short one-line error text stored in items.last_error."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


@dataclass(slots=True)
class StageContext:
    repos: Repositories
    ai: AIProvider | None = None
    publisher: Publisher | None = None
    now: datetime = field(default_factory=utcnow)
    # Effective runtime snapshot for this item (its pinned version, or the
    # active cycle version when the row predates config pinning).
    runtime_config: RuntimeConfig | None = None


class Stage(ABC):
    """Takes an item in `from_status` and leaves it in the next status (or a side state)."""

    name: ClassVar[str]
    from_status: ClassVar[ItemStatus]

    @abstractmethod
    def process(self, item: Item, ctx: StageContext) -> None:
        """Advance `item` using the repositories in `ctx`."""
