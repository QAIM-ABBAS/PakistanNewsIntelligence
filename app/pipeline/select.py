"""Stage deduped -> selected, or -> irrelevant: keyword filter then AI scoring."""

from __future__ import annotations

from collections.abc import Sequence

from app.ai.base import ArticleForScoring
from app.ai.scoring import parse_score_response
from app.core.filters import SelectionSettings, default_filters_config
from app.core.statuses import ItemStatus
from app.db.models import Item
from app.pipeline.similarity import matches_any_keyword, prepare_keyword
from app.pipeline.stage import PermanentError, Stage, StageContext


class SelectStage(Stage):
    name = "select"
    from_status = ItemStatus.DEDUPED

    def __init__(
        self,
        *,
        keywords: Sequence[str] | None = None,
        selection: SelectionSettings | None = None,
    ) -> None:
        config = None
        if keywords is None or selection is None:
            config = default_filters_config()
        raw_keywords = config.keywords if keywords is None and config else keywords
        self._selection = selection or (config.selection if config else SelectionSettings())
        if not raw_keywords:
            raise ValueError("select stage needs at least one keyword")
        self._keywords = tuple(prepare_keyword(keyword) for keyword in raw_keywords)

    def process(self, item: Item, ctx: StageContext) -> None:
        runtime = ctx.runtime_config
        if runtime is not None:
            keywords = tuple(prepare_keyword(keyword) for keyword in runtime.filters.keywords)
            selection = runtime.filters.selection
            scoring_prompt = runtime.prompt("scoring")
            prompt_text = scoring_prompt.content if scoring_prompt is not None else None
            prompt_version = scoring_prompt.version if scoring_prompt is not None else None
            model = runtime.settings.nvidia_scoring_model
        else:
            keywords = self._keywords
            selection = self._selection
            prompt_text = None
            prompt_version = None
            model = None
        if not matches_any_keyword(item.title, item.body, keywords):
            ctx.repos.items.transition(
                item,
                ItemStatus.IRRELEVANT,
                actor="processor",
                action="select.irrelevant",
                at=ctx.now,
            )
            return

        if ctx.ai is None:
            raise PermanentError("select stage needs an AI provider for scoring")
        raw = ctx.ai.score_item(
            ArticleForScoring(
                title=item.title,
                body=item.body,
                language=item.language,
                url=item.canonical_url,
                prompt=prompt_text,
                prompt_version=prompt_version,
                model=model,
            )
        )
        score = parse_score_response(raw)
        ctx.repos.items.set_score(
            item,
            importance=score.importance,
            category=score.category.value,
        )
        if (
            score.relevance >= selection.min_relevance
            and score.importance >= selection.min_importance
        ):
            ctx.repos.items.transition(
                item,
                ItemStatus.SELECTED,
                actor="processor",
                action="select.selected",
                details={"relevance": score.relevance, "importance": score.importance},
                at=ctx.now,
            )
        else:
            ctx.repos.items.transition(
                item,
                ItemStatus.IRRELEVANT,
                actor="processor",
                action="select.irrelevant",
                details={"relevance": score.relevance, "importance": score.importance},
                at=ctx.now,
            )
