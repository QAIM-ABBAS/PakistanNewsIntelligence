"""Deterministic in-memory AI provider for tests."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence

from app.ai.base import (
    AIProvider,
    ArticleForScoring,
    ArticleForWriting,
    ScoreDraft,
    SummaryDraft,
)

DEFAULT_SCORE_JSON = '{"relevance": 4, "importance": 4, "category": "politics"}'
DEFAULT_EMBEDDING_DIMENSION = 64


def _hash_embedding(text: str, dimension: int) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    index = int.from_bytes(digest[:8], "big") % dimension
    vector = [0.0] * dimension
    vector[index] = 1.0
    return vector


class FakeAIProvider(AIProvider):
    def __init__(
        self,
        *,
        model: str = "fake-model",
        prompt_version: str = "fake-summary-v1",
        fail_times: int = 0,
        error: Exception | None = None,
        score_response: str = DEFAULT_SCORE_JSON,
        score_handler: Callable[[ArticleForScoring], str] | None = None,
        embed_handler: Callable[[str], Sequence[float]] | None = None,
        embedding_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        embedding_tag: str = "fake:fake-model",
        score_fail_times: int = 0,
        score_error: Exception | None = None,
        embed_error: Exception | None = None,
        write_handler: Callable[[ArticleForWriting], SummaryDraft] | None = None,
    ) -> None:
        self.model = model
        self.prompt_version = prompt_version
        self.fail_times = fail_times
        self.error = error or RuntimeError("fake AI failure")
        self.write_handler = write_handler
        self.calls: list[ArticleForWriting] = []
        self.score_response = score_response
        self.score_handler = score_handler
        self.embed_handler = embed_handler
        self._embedding_dimension = embedding_dimension
        self._embedding_tag = embedding_tag
        self.score_fail_times = score_fail_times
        self.score_error = score_error or RuntimeError("fake scoring failure")
        self.embed_error = embed_error
        self.score_calls: list[ArticleForScoring] = []
        self.embed_calls: list[list[str]] = []

    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        self.calls.append(article)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
        if self.write_handler is not None:
            return self.write_handler(article)
        # Headline-only items (no body) get a translated headline and no summary.
        summary = f"خلاصه آزمایشی: {article.title}" if article.body else None
        body_words = len(article.body.split()) if article.body else 0
        return SummaryDraft(
            title=f"[ترجمه آزمایشی] {article.title}",
            summary=summary,
            model=self.model,
            prompt_version=self.prompt_version,
            tokens_in=max(1, len(article.title.split()) + body_words),
            tokens_out=len((summary or "").split()),
        )

    def score_item(self, article: ArticleForScoring) -> str:
        self.score_calls.append(article)
        if self.score_fail_times > 0:
            self.score_fail_times -= 1
            raise self.score_error
        if self.score_handler is not None:
            return self.score_handler(article)
        return self.score_response

    @property
    def embedding_tag(self) -> str:
        return self._embedding_tag

    @property
    def embedding_dimension(self) -> int | None:
        return self._embedding_dimension

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.embed_calls.append(list(texts))
        if self.embed_error is not None:
            raise self.embed_error
        if self.embed_handler is not None:
            return [list(self.embed_handler(text)) for text in texts]
        return [_hash_embedding(text, self._embedding_dimension) for text in texts]

    def parsed_score(self, article: ArticleForScoring) -> ScoreDraft:
        """Convenience for unit tests: score and validate JSON through the pipeline parser."""
        from app.ai.scoring import parse_score_response

        return parse_score_response(self.score_item(article))
