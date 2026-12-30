"""Stage new -> extracted: keep long feed text, otherwise fetch the article page."""

from __future__ import annotations

from app.core.logging import get_logger
from app.core.statuses import BodyOrigin, ItemStatus
from app.db.models import Item
from app.extraction import PageExtractor
from app.pipeline.stage import Stage, StageContext
from app.sources.google_news import is_google_news_wrapper

DEFAULT_MIN_CHARS = 500

logger = get_logger(__name__)


class ExtractStage(Stage):
    name = "extract"
    from_status = ItemStatus.NEW

    def __init__(
        self,
        extractor: PageExtractor | None = None,
        *,
        min_chars: int = DEFAULT_MIN_CHARS,
    ) -> None:
        if min_chars < 1:
            raise ValueError("min_chars must be >= 1")
        self._extractor = extractor
        self._min_chars = min_chars

    def process(self, item: Item, ctx: StageContext) -> None:
        min_chars = (
            ctx.runtime_config.settings.extract_min_chars
            if ctx.runtime_config is not None
            else self._min_chars
        )
        body = item.body.strip() if isinstance(item.body, str) else ""
        if len(body) < min_chars:
            source = ctx.repos.sources.get(item.source_id)
            can_fetch_page = (
                self._extractor is not None
                and source is not None
                and source.fetch_pages
                and source.type != "playwright"
                and not is_google_news_wrapper(item.canonical_url)
            )
            if can_fetch_page and self._extractor is not None:
                page_text = self._extractor.extract_text(item.canonical_url)
                if isinstance(page_text, str):
                    page_text = page_text.strip()
                    if page_text and len(page_text) > len(body):
                        ctx.repos.items.set_body(item, body=page_text, origin=BodyOrigin.PAGE)
                        body = page_text
            else:
                page_text = None
        else:
            page_text = None

        if body:
            if item.body_origin == BodyOrigin.NONE:
                ctx.repos.items.set_body(item, body=body, origin=BodyOrigin.FEED)
        else:
            ctx.repos.items.set_body(item, body=None, origin=BodyOrigin.NONE)
            if not page_text:
                logger.info("item %s has no text; continuing headline-only", item.id)
        ctx.repos.items.transition(
            item,
            ItemStatus.EXTRACTED,
            actor="processor",
            action="extract.completed",
            at=ctx.now,
        )
