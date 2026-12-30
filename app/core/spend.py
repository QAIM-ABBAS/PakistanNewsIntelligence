"""Shared daily AI token-spend helpers (UTC day bounds and estimated USD cost)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

TOKENS_PER_MILLION = Decimal(1_000_000)


def utc_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    """Return [UTC day start, next UTC midnight) for the given timestamp."""
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start, day_start + timedelta(days=1)


def estimate_cost_usd(
    tokens_in: int,
    tokens_out: int,
    *,
    input_price_per_million_usd: Decimal,
    output_price_per_million_usd: Decimal,
) -> Decimal:
    """Estimate USD cost from recorded token counts and per-million-token prices."""
    return (
        Decimal(tokens_in) * input_price_per_million_usd
        + Decimal(tokens_out) * output_price_per_million_usd
    ) / TOKENS_PER_MILLION
