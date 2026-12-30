"""Stage extracted -> deduped, or -> duplicate: URL, title, then embeddings over 72h."""

from __future__ import annotations

import logging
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

logger = logging.getLogger(__name__)
MAX_TAG_SETTLE_ITERATIONS = 3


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

    def _text_for(self, item: Item, settings: DedupeSettings | None = None) -> str:
        active = settings or self._settings
        return embedding_text(
            item.title,
            item.body,
            max_chars=active.embedding_max_chars,
        )

    def _ensure_embeddings(
        self,
        item: Item,
        candidates: list[Item],
        ctx: StageContext,
        settings: DedupeSettings | None = None,
    ) -> bool:
        """Ensure current item and cached candidates use the active provider/model tag.

        One batch request covers the current item plus any cached vectors from an old
        provider/model; returns False when the embedding step degraded to URL/title only.
        """
        if ctx.ai is None:
            raise PermanentError("dedupe stage needs an AI provider for embeddings")
        for _ in range(MAX_TAG_SETTLE_ITERATIONS):
            tag = ctx.ai.embedding_tag
            pending: list[Item] = []
            texts: list[str] = []
            if item.embedding is None or item.embedding_tag != tag:
                pending.append(item)
                texts.append(self._text_for(item, settings))
            for candidate in candidates:
                # Only re-embed candidates that already have a cached vector; never
                # spend embedding calls on unprocessed rows with no vector yet.
                if candidate.embedding is None or candidate.embedding_tag == tag:
                    continue
                pending.append(candidate)
                texts.append(self._text_for(candidate, settings))
            if not pending:
                return True
            try:
                vectors = validate_embeddings(ctx.ai.embed_texts(texts), len(texts))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "dedupe item %d: dedupe_mode=degraded (embedding provider failed: %s)",
                    item.id,
                    error,
                )
                return False
            resolved_tag = ctx.ai.embedding_tag
            for target, vector in zip(pending, vectors, strict=True):
                ctx.repos.items.set_embedding(target, vector, embedding_tag=resolved_tag)
            if resolved_tag == tag:
                return True
            # The provider resolved to a fallback model/tag during the call. Loop to
            # re-embed anything still carrying the previous tag under the resolved one.
        logger.warning(
            "dedupe item %d: dedupe_mode=degraded (embedding provider tag did not settle)",
            item.id,
        )
        return False

    def process(self, item: Item, ctx: StageContext) -> None:
        settings = (
            ctx.runtime_config.filters.dedupe if ctx.runtime_config is not None else self._settings
        )
        window_start = ctx.now - timedelta(hours=settings.window_hours)
        candidates = ctx.repos.items.list_recent_originals(
            window_start=window_start,
            before_id=item.id,
        )

        # 1. URL match: canonicalize again so unnormalized legacy rows still match.
        url_key = _canonical_url(item.canonical_url)
        for candidate in candidates:
            if _canonical_url(candidate.canonical_url) == url_key:
                ctx.repos.items.mark_duplicate(
                    item, original_id=candidate.id, actor="processor", at=ctx.now
                )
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
            ctx.repos.items.mark_duplicate(
                item, original_id=best_title_id, actor="processor", at=ctx.now
            )
            return

        # 3. Multilingual embedding cosine similarity over the recent window.
        if not self._ensure_embeddings(item, candidates, ctx, settings):
            ctx.repos.items.transition(
                item,
                ItemStatus.DEDUPED,
                actor="processor",
                action="dedupe.completed",
                at=ctx.now,
            )
            return
        if ctx.ai is None:
            raise PermanentError("dedupe stage needs an AI provider for embeddings")
        active_tag = ctx.ai.embedding_tag
        if item.embedding is None or item.embedding_tag != active_tag:
            ctx.repos.items.transition(
                item,
                ItemStatus.DEDUPED,
                actor="processor",
                action="dedupe.completed",
                at=ctx.now,
            )
            return
        embedding = validate_embeddings([list(item.embedding)], 1)[0]
        best_embedding_id: int | None = None
        best_embedding_score = 0.0
        for candidate in candidates:
            if candidate.embedding is None or candidate.embedding_tag != active_tag:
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
            ctx.repos.items.mark_duplicate(
                item, original_id=best_embedding_id, actor="processor", at=ctx.now
            )
            return

        ctx.repos.items.transition(
            item,
            ItemStatus.DEDUPED,
            actor="processor",
            action="dedupe.completed",
            at=ctx.now,
        )
