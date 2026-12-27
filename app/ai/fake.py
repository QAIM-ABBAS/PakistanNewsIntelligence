"""Deterministic in-memory AI provider for tests."""

from __future__ import annotations

from app.ai.base import AIProvider, ArticleForWriting, SummaryDraft


class FakeAIProvider(AIProvider):
    def __init__(
        self,
        *,
        model: str = "fake-model",
        prompt_version: str = "fake-summary-v1",
        fail_times: int = 0,
        error: Exception | None = None,
    ) -> None:
        self.model = model
        self.prompt_version = prompt_version
        self.fail_times = fail_times
        self.error = error or RuntimeError("fake AI failure")
        self.calls: list[ArticleForWriting] = []

    def write_summary(self, article: ArticleForWriting) -> SummaryDraft:
        self.calls.append(article)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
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
