"""Stage deduped -> selected. Phase 4 fills in relevance/importance scoring here."""

from __future__ import annotations

from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.stage import Stage, StageContext


class SelectStage(Stage):
    name = "select"
    from_status = ItemStatus.DEDUPED

    def process(self, item: Item, ctx: StageContext) -> None:
        # Phase 4: keyword pre-filter, then AI scoring of relevance, importance and
        # category. Items below the importance threshold move to `irrelevant`.
        ctx.repos.items.transition(item, ItemStatus.SELECTED)
