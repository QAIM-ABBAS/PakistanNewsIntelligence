"""Stage selected -> ready: Persian title/summary, token logging and daily spend cap."""

from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from app.ai.base import ArticleForWriting
from app.ai.writing import SummaryValidationError, validate_summary_draft
from app.core.settings import (
    DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD,
    DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD,
    DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD,
)
from app.core.spend import estimate_cost_usd, utc_day_bounds
from app.core.statuses import BodyOrigin, ItemStatus, OutputKind
from app.db.models import Item
from app.pipeline.stage import DeferredError, PermanentError, Stage, StageContext

logger = logging.getLogger(__name__)


def _non_negative_decimal(name: str, value: Decimal | int | str) -> Decimal:
    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative number") from exc
    if not decimal_value.is_finite() or decimal_value < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return decimal_value


class WriteStage(Stage):
    name = "write"
    from_status = ItemStatus.SELECTED

    def __init__(
        self,
        *,
        daily_spend_limit_usd: Decimal | int | str = DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD,
        input_price_per_million_usd: Decimal
        | int
        | str = DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD,
        output_price_per_million_usd: Decimal
        | int
        | str = DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD,
    ) -> None:
        self._daily_limit = _non_negative_decimal("daily_spend_limit_usd", daily_spend_limit_usd)
        self._input_price = _non_negative_decimal(
            "input_price_per_million_usd", input_price_per_million_usd
        )
        self._output_price = _non_negative_decimal(
            "output_price_per_million_usd", output_price_per_million_usd
        )

    def _cost(
        self,
        tokens_in: int,
        tokens_out: int,
        input_price: Decimal | None = None,
        output_price: Decimal | None = None,
    ) -> Decimal:
        return estimate_cost_usd(
            tokens_in,
            tokens_out,
            input_price_per_million_usd=(
                input_price if input_price is not None else self._input_price
            ),
            output_price_per_million_usd=(
                output_price if output_price is not None else self._output_price
            ),
        )

    def _enforce_daily_limit(
        self,
        ctx: StageContext,
        *,
        daily_limit: Decimal | None = None,
        input_price: Decimal | None = None,
        output_price: Decimal | None = None,
    ) -> None:
        limit = daily_limit if daily_limit is not None else self._daily_limit
        day_start, next_day = utc_day_bounds(ctx.now)
        tokens_in, tokens_out = ctx.repos.outputs.token_totals_between(
            start=day_start, end=next_day
        )
        spent = self._cost(tokens_in, tokens_out, input_price, output_price)
        if spent >= limit:
            raise DeferredError(
                "daily AI spend limit reached: "
                f"estimated ${spent:.6f} >= ${limit:.6f}; "
                f"retry after {next_day.isoformat()}",
                retry_at=next_day,
            )

    def process(self, item: Item, ctx: StageContext) -> None:
        if ctx.ai is None:
            raise PermanentError("write stage needs an AI provider")
        if item.source is None:
            raise PermanentError(f"item {item.id} has no source")
        runtime = ctx.runtime_config
        if runtime is not None:
            daily_limit = runtime.settings.ai_daily_spend_limit_usd
            input_price = runtime.settings.nvidia_input_price_per_million_usd
            output_price = runtime.settings.nvidia_output_price_per_million_usd
            writing_prompt = runtime.prompt("writing")
            prompt_text = writing_prompt.content if writing_prompt is not None else None
            prompt_version = writing_prompt.version if writing_prompt is not None else None
            model = runtime.settings.nvidia_writing_model
        else:
            daily_limit = self._daily_limit
            input_price = self._input_price
            output_price = self._output_price
            prompt_text = None
            prompt_version = None
            model = None
        self._enforce_daily_limit(
            ctx,
            daily_limit=daily_limit,
            input_price=input_price,
            output_price=output_price,
        )
        headline_only = item.body_origin == BodyOrigin.NONE or not (item.body and item.body.strip())
        draft = ctx.ai.write_summary(
            ArticleForWriting(
                title=item.title,
                body=item.body,
                body_origin=item.body_origin,
                source_name=item.source.name,
                language=item.language,
                url=item.canonical_url,
                prompt=prompt_text,
                prompt_version=prompt_version,
                model=model,
            )
        )
        try:
            draft = validate_summary_draft(draft, headline_only=headline_only)
        except SummaryValidationError as exc:
            raise SummaryValidationError(f"invalid writing output: {exc}") from exc
        output = ctx.repos.outputs.create(
            item_id=item.id,
            kind=OutputKind.SUMMARY,
            language="fa",
            title_text=draft.title,
            body_text=draft.summary,
            model=draft.model,
            prompt_version=draft.prompt_version,
            tokens_in=draft.tokens_in,
            tokens_out=draft.tokens_out,
            created_at=ctx.now,
        )
        ctx.repos.items.transition(
            item,
            ItemStatus.READY,
            actor="processor",
            action="write.completed",
            details={"output_id": output.id, "model": draft.model},
            at=ctx.now,
        )
        cost = self._cost(draft.tokens_in, draft.tokens_out, input_price, output_price)
        logger.info(
            "writing item %d: output %d model=%s prompt_version=%s "
            "tokens_in=%d tokens_out=%d estimated_cost_usd=%.6f",
            item.id,
            output.id,
            draft.model,
            draft.prompt_version,
            draft.tokens_in,
            draft.tokens_out,
            cost,
        )
