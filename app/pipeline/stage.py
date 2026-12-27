"""Shared stage primitives: context, errors and the Stage contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from app.ai.base import AIProvider
from app.core.statuses import ItemStatus
from app.db.models import Item, utcnow
from app.db.repositories import Repositories
from app.publishing.base import Publisher


class StageError(Exception):
    """Base class for errors raised by stages."""


class PermanentError(StageError):
    """Retrying cannot help; the item is marked failed immediately."""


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


class Stage(ABC):
    """Takes an item in `from_status` and leaves it in the next status (or a side state)."""

    name: ClassVar[str]
    from_status: ClassVar[ItemStatus]

    @abstractmethod
    def process(self, item: Item, ctx: StageContext) -> None:
        """Advance `item` using the repositories in `ctx`."""
