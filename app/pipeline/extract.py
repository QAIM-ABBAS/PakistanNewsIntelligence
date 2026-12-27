"""Stage new -> extracted. Phase 3 fills in text extraction here."""

from __future__ import annotations

from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.stage import Stage, StageContext


class ExtractStage(Stage):
    name = "extract"
    from_status = ItemStatus.NEW

    def process(self, item: Item, ctx: StageContext) -> None:
        # Phase 3: keep sufficiently long feed text, otherwise fetch the page text
        # (only when the source allows fetch_pages; respect robots.txt, timeouts
        # and per-site rate limits). Items with no text become body_origin = none.
        ctx.repos.items.transition(item, ItemStatus.EXTRACTED)
