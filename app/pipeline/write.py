"""Stage selected -> ready: call the AI provider and store the summary output."""

from __future__ import annotations

from app.ai.base import ArticleForWriting
from app.core.statuses import ItemStatus, OutputKind
from app.db.models import Item
from app.pipeline.stage import PermanentError, Stage, StageContext


class WriteStage(Stage):
    name = "write"
    from_status = ItemStatus.SELECTED

    def process(self, item: Item, ctx: StageContext) -> None:
        if ctx.ai is None:
            raise PermanentError("write stage needs an AI provider")
        if item.source is None:
            raise PermanentError(f"item {item.id} has no source")
        draft = ctx.ai.write_summary(
            ArticleForWriting(
                title=item.title,
                body=item.body,
                body_origin=item.body_origin,
                source_name=item.source.name,
                language=item.language,
                url=item.canonical_url,
            )
        )
        # MVP output is Persian only; model and prompt version are stored on every output.
        ctx.repos.outputs.create(
            item_id=item.id,
            kind=OutputKind.SUMMARY,
            language="fa",
            title_text=draft.title,
            body_text=draft.summary,
            model=draft.model,
            prompt_version=draft.prompt_version,
            tokens_in=draft.tokens_in,
            tokens_out=draft.tokens_out,
        )
        ctx.repos.items.transition(item, ItemStatus.READY)
