"""In-memory source adapter used by tests and local checks."""

from __future__ import annotations

from collections.abc import Sequence

from app.sources.base import RawItem, SourceAdapter
from app.sources.config import SourceConfig


class FakeSource(SourceAdapter):
    def __init__(self, config: SourceConfig, items: Sequence[RawItem] | None = None) -> None:
        super().__init__(config)
        self._items = list(items or [])
        self.fetch_calls = 0

    def fetch_items(self) -> list[RawItem]:
        self.fetch_calls += 1
        return list(self._items)

    def add_item(self, item: RawItem) -> None:
        self._items.append(item)
