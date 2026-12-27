"""Stage ready -> pending_approval. Phase 6 sends the draft to approvers here."""

from __future__ import annotations

from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.stage import Stage, StageContext


class SubmitStage(Stage):
    name = "submit"
    from_status = ItemStatus.READY

    def process(self, item: Item, ctx: StageContext) -> None:
        # Phase 6: send the draft to the approver in Telegram with Approve/Reject buttons.
        ctx.repos.items.transition(item, ItemStatus.PENDING_APPROVAL)
