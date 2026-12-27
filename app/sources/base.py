"""Source adapter interface. Pipeline code depends only on this interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from app.sources.config import SourceConfig


@dataclass(frozen=True, slots=True)
class RawItem:
    """One item as fetched from a source feed, before it is saved to the database."""

    url: str
    title: str
    text: str | None = None
    published_at: datetime | None = None


class SourceAdapter(ABC):
    """Interface every source type implements (the RSS adapter arrives in Phase 2)."""

    def __init__(self, config: SourceConfig) -> None:
        self.config = config

    @abstractmethod
    def fetch_items(self) -> list[RawItem]:
        """Fetch the source's current items."""
