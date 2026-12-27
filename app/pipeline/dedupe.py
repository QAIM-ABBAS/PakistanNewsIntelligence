"""Stage extracted -> deduped, or -> duplicate: URL, title, then embeddings over 72h."""

from __future__ import annotations

from datetime import timedelta

from app.core.filters import DedupeSettings, default_filters_config
from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.similarity import (
    cosine_similarity,
    title_similarity,
    validate_embeddings,
)
from app.pipeline.stage import PermanentError, Stage, StageContext
from app.sources.urls import InvalidURL, normalize_url


def _canonical_url(url: str) -> str:
    """Normalize stored URLs defensively (older rows may not be canonicalized)."""
    try:
        return normalize_url(url)
    except InvalidURL:
        return url.strip()


def embedding_text(title: str, body: str | None, *, max_chars: int) -> str:
    """Title plus the start of the body, capped at `max_chars` body characters."""
    title_text = " ".join(title.split())
    body_text = " ".join((body or "").split())[:max_chars]
    if body_text:
        return f"{title_text}\n{body_text}"
    return title_text


class DedupeStage(Stage):
    name = "dedupe"
    from_status = ItemStatus.EXTRACTED

    def __init__(self, settings: DedupeSettings | None = None) -> None:
        self._settings = settings or default_filters_config().dedupe

    def _ensure_embedding(self, item: Item, ctx: StageContext) -> list[float]:
        if item.embedding is not None:
            return validate_embeddings([list(item.embedding)], 1)[0]
        if ctx.ai is None:
            raise PermanentError("dedupe stage needs an AI provider for embeddings")
        text = embedding_text(
            item.title,
            item.body,
            max_chars=self._settings.embedding_max_chars,
        )
        vectors = validate_embeddings(ctx.ai.embed_texts([text]), 1)
        embedding = vectors[0]
        ctx.repos.items.set_embedding(item, embedding)
        return embedding

    def process(self, item: Item, ctx: StageContext) -> None:
        settings = self._settings
        window_start = ctx.now - timedelta(hours=settings.window_hours)
        candidates = ctx.repos.items.list_recent_originals(
            window_start=window_start,
            before_id=item.id,
        )

        # 1. URL match: canonicalize again so unnormalized legacy rows still match.
        url_key = _canonical_url(item.canonical_url)
        for candidate in candidates:
            if _canonical_url(candidate.canonical_url) == url_key:
                ctx.repos.items.mark_duplicate(item, original_id=candidate.id)
                return

        # 2. Title similarity: normalized token Dice over the recent window.
        best_title_id: int | None = None
        best_title_score = 0.0
        for candidate in candidates:
            score = title_similarity(item.title, candidate.title)
            if score >= settings.title_similarity_threshold and (
                best_title_id is None
                or score > best_title_score
                or (score == best_title_score and candidate.id < best_title_id)
            ):
                best_title_id = candidate.id
                best_title_score = score
        if best_title_id is not None:
            ctx.repos.items.mark_duplicate(item, original_id=best_title_id)
            return

        # 3. Multilingual embedding cosine similarity over the recent window.
        embedding = self._ensure_embedding(item, ctx)
        best_embedding_id: int | None = None
        best_embedding_score = 0.0
        for candidate in candidates:
            if candidate.embedding is None:
                continue
            candidate_embedding = [float(value) for value in candidate.embedding]
            if len(candidate_embedding) != len(embedding):
                continue
            score = cosine_similarity(embedding, candidate_embedding)
            if score >= settings.embedding_similarity_threshold and (
                best_embedding_id is None
                or score > best_embedding_score
                or (score == best_embedding_score and candidate.id < best_embedding_id)
            ):
                best_embedding_id = candidate.id
                best_embedding_score = score
        if best_embedding_id is not None:
            ctx.repos.items.mark_duplicate(item, original_id=best_embedding_id)
            return

        ctx.repos.items.transition(item, ItemStatus.DEDUPED)
