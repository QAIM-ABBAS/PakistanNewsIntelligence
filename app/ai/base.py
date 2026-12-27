"""AI provider interface. Pipeline code depends only on this interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.core.statuses import BodyOrigin


@dataclass(frozen=True, slots=True)
class ArticleForWriting:
    """Article content passed to the AI provider (no ORM objects cross this boundary)."""

    title: str
    body: str | None
    body_origin: BodyOrigin
    source_name: str
    language: str
    url: str


@dataclass(frozen=True, slots=True)
class SummaryDraft:
    """Generated Persian title/summary plus provenance stored on every output."""

    title: str
    summary: str | None
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int


class AIProvider(ABC):
    """Interface every AI vendor implements."""

    @abstractmethod
    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        """Write a Persian title and short summary (None for headline-only items)."""
