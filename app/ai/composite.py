"""Composite AI provider: NVIDIA chat/scoring/writing plus a selectable embedder."""

from __future__ import annotations

from collections.abc import Sequence

from app.ai.base import (
    AIProvider,
    ArticleForScoring,
    ArticleForWriting,
    EmbeddingProvider,
    SummaryDraft,
)


class CompositeAIProvider(AIProvider):
    """Delegates scoring/writing to NVIDIA and embeddings to the configured provider."""

    def __init__(self, *, chat: AIProvider, embedder: EmbeddingProvider) -> None:
        self._chat = chat
        self._embedder = embedder

    @property
    def embedding_tag(self) -> str:
        return self._embedder.embedding_tag

    @property
    def embedding_dimension(self) -> int | None:
        return self._embedder.embedding_dimension

    def score_item(self, article: ArticleForScoring) -> str:
        return self._chat.score_item(article)

    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        return self._chat.write_summary(article)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embedder.embed_texts(texts)

    def close(self) -> None:
        close = getattr(self._embedder, "close", None)
        if callable(close):
            close()
        close_chat = getattr(self._chat, "close", None)
        if callable(close_chat):
            close_chat()

    def __enter__(self) -> CompositeAIProvider:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
