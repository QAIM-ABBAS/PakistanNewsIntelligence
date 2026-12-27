"""Stage selected -> ready: Persian title/summary, token logging and daily spend cap."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from app.ai.base import ArticleForWriting
from app.ai.writing import SummaryValidationError, validate_summary_draft
from app.core.settings import (
    DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD,
    DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD,
    DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD,
)
from app.core.statuses import BodyOrigin, ItemStatus, OutputKind
from app.db.models import Item
from app.pipeline.stage import DeferredError, PermanentError, Stage, StageContext

TOKENS_PER_MILLION = Decimal(1_000_000)
logger = logging.getLogger(__name__)


def _non_negative_decimal(name: str, value: Decimal | int | str) -> Decimal:
    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative number") from exc
    if not decimal_value.is_finite() or decimal_value < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return decimal_value


def _utc_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start, day_start + timedelta(days=1)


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

    def _cost(self, tokens_in: int, tokens_out: int) -> Decimal:
        return (
            Decimal(tokens_in) * self._input_price + Decimal(tokens_out) * self._output_price
        ) / TOKENS_PER_MILLION

    def _enforce_daily_limit(self, ctx: StageContext) -> None:
        day_start, next_day = _utc_day_bounds(ctx.now)
        tokens_in, tokens_out = ctx.repos.outputs.token_totals_between(
            start=day_start, end=next_day
        )
        spent = self._cost(tokens_in, tokens_out)
        if spent >= self._daily_limit:
            raise DeferredError(
                "daily AI spend limit reached: "
                f"estimated ${spent:.6f} >= ${self._daily_limit:.6f}; "
                f"retry after {next_day.isoformat()}",
                retry_at=next_day,
            )

    def process(self, item: Item, ctx: StageContext) -> None:
        if ctx.ai is None:
            raise PermanentError("write stage needs an AI provider")
        if item.source is None:
            raise PermanentError(f"item {item.id} has no source")
        self._enforce_daily_limit(ctx)
        headline_only = item.body_origin == BodyOrigin.NONE or not (item.body and item.body.strip())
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
        ctx.repos.items.transition(item, ItemStatus.READY)
        cost = self._cost(draft.tokens_in, draft.tokens_out)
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
