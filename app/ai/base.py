"""AI provider interfaces. Pipeline code depends only on these capabilities."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.categories import Category
from app.core.statuses import BodyOrigin


class AIProviderError(RuntimeError):
    """A provider request failed in a way the pipeline may retry."""


@dataclass(frozen=True, slots=True)
class ArticleForScoring:
    """Article content passed to relevance scoring (no ORM objects cross this boundary)."""

    title: str
    body: str | None
    language: str
    url: str
    # Optional per-item overrides from the item's pinned config version.
    prompt: str | None = None
    prompt_version: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class ScoreDraft:
    """Validated relevance/importance/category assessment."""

    relevance: int
    importance: int
    category: Category


@dataclass(frozen=True, slots=True)
class ArticleForWriting:
    """Article content passed to the AI provider (no ORM objects cross this boundary)."""

    title: str
    body: str | None
    body_origin: BodyOrigin
    source_name: str
    language: str
    url: str
    # Optional per-item overrides from the item's pinned config version.
    prompt: str | None = None
    prompt_version: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class SummaryDraft:
    """Generated Persian title/summary plus provenance stored on every output."""

    title: str
    summary: str | None
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int


class ScoringProvider(ABC):
    """Returns raw JSON text; the pipeline validates it with the shared schema."""

    @abstractmethod
    def score_item(self, article: ArticleForScoring) -> str:
        """Score relevance and importance (1-5) and choose a category as JSON."""


class EmbeddingProvider(ABC):
    """Produces multilingual text embeddings for dedupe."""

    @property
    @abstractmethod
    def embedding_tag(self) -> str:
        """Provider+model namespace stored alongside vectors (e.g. ``jina:<model>``)."""

    @property
    def embedding_dimension(self) -> int | None:
        """Known vector dimension after resolution (None until known)."""
        return None

    @abstractmethod
    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one embedding vector per input text, in input order."""


class SummaryProvider(ABC):
    """Writes the Persian title and short summary."""

    @abstractmethod
    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        """Write a Persian title and short summary (None for headline-only items)."""


class AIProvider(SummaryProvider, ScoringProvider, EmbeddingProvider, ABC):
    """Combined provider interface implemented by fakes and full vendor providers."""
