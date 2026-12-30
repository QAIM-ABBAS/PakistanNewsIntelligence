"""Stage ready -> pending_approval (approval mode) or approved (auto mode)."""

from __future__ import annotations

from app.core.publishing import PublishingMode
from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.stage import PermanentError, Stage, StageContext


class SubmitStage(Stage):
    name = "submit"
    from_status = ItemStatus.READY

    def __init__(
        self,
        *,
        mode: PublishingMode = PublishingMode.APPROVAL,
        channel: str | None = None,
    ) -> None:
        self._mode = mode if isinstance(mode, PublishingMode) else PublishingMode(mode)
        cleaned_channel = channel.strip() if isinstance(channel, str) else None
        if self._mode is PublishingMode.AUTO and not cleaned_channel:
            raise ValueError("channel is required in auto publishing mode")
        self._channel = cleaned_channel

    def process(self, item: Item, ctx: StageContext) -> None:
        runtime = ctx.runtime_config
        if runtime is not None:
            mode = runtime.settings.publishing_mode
            channel = runtime.settings.telegram_channel_id
        else:
            mode = self._mode
            channel = self._channel
        if mode is PublishingMode.AUTO:
            output = ctx.repos.outputs.get_summary_for_item(item.id)
            if output is None:
                raise PermanentError(f"item {item.id} has no summary output to auto-approve")
            if channel is None:
                raise PermanentError("auto publishing mode requires a channel")
            ctx.repos.publications.create_placeholder(
                output_id=output.id, channel=channel, approved_by="auto"
            )
            ctx.repos.items.transition(
                item,
                ItemStatus.APPROVED,
                actor="bot",
                action="submit.auto_approved",
                details={"channel": channel},
                at=ctx.now,
            )
            return
        ctx.repos.items.transition(
            item,
            ItemStatus.PENDING_APPROVAL,
            actor="bot",
            action="submit.pending_approval",
            at=ctx.now,
        )
