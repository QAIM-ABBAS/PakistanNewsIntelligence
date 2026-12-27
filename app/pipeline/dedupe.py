"""Stage extracted -> deduped. Phase 4 fills in duplicate detection here."""

from __future__ import annotations

from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.stage import Stage, StageContext


class DedupeStage(Stage):
    name = "dedupe"
    from_status = ItemStatus.EXTRACTED

    def process(self, item: Item, ctx: StageContext) -> None:
        # Phase 4: URL match, title similarity, then embedding similarity over the
        # last 72 hours. A duplicate moves to the side state `duplicate` with
        # duplicate_of pointing at the original item.
        ctx.repos.items.transition(item, ItemStatus.DEDUPED)
