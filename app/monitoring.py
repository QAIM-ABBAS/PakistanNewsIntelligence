"""Phase 7 admin alerts: detect operational problems and send cooldown-deduplicated alerts."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import (
    DEFAULT_ALERT_COOLDOWN_SECONDS,
    DEFAULT_ALERT_ITEMS_FAILING_THRESHOLD,
    DEFAULT_ALERT_ITEMS_FAILING_WINDOW_SECONDS,
    DEFAULT_ALERT_QUEUE_MAX_AGE_SECONDS,
    DEFAULT_ALERT_QUEUE_MAX_ITEMS,
    DEFAULT_ALERT_SOURCE_SILENT_SECONDS,
    DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD,
    DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD,
    DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD,
    Settings,
)
from app.core.spend import estimate_cost_usd, utc_day_bounds
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.publishing.base import AdminNotifier

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AlertPolicy:
    cooldown_seconds: float = DEFAULT_ALERT_COOLDOWN_SECONDS
    source_silent_seconds: float = DEFAULT_ALERT_SOURCE_SILENT_SECONDS
    items_failing_window_seconds: float = DEFAULT_ALERT_ITEMS_FAILING_WINDOW_SECONDS
    items_failing_threshold: int = DEFAULT_ALERT_ITEMS_FAILING_THRESHOLD
    queue_max_items: int = DEFAULT_ALERT_QUEUE_MAX_ITEMS
    queue_max_age_seconds: float = DEFAULT_ALERT_QUEUE_MAX_AGE_SECONDS
    daily_spend_limit_usd: Decimal = DEFAULT_NVIDIA_DAILY_SPEND_LIMIT_USD
    input_price_per_million_usd: Decimal = DEFAULT_NVIDIA_INPUT_PRICE_PER_MILLION_USD
    output_price_per_million_usd: Decimal = DEFAULT_NVIDIA_OUTPUT_PRICE_PER_MILLION_USD

    @classmethod
    def from_settings(cls, settings: Settings) -> AlertPolicy:
        return cls(
            cooldown_seconds=settings.telegram_alert_cooldown_seconds,
            source_silent_seconds=settings.alert_source_silent_seconds,
            items_failing_window_seconds=settings.alert_items_failing_window_seconds,
            items_failing_threshold=settings.alert_items_failing_threshold,
            queue_max_items=settings.alert_queue_max_items,
            queue_max_age_seconds=settings.alert_queue_max_age_seconds,
            daily_spend_limit_usd=settings.ai_daily_spend_limit_usd,
            input_price_per_million_usd=settings.nvidia_input_price_per_million_usd,
            output_price_per_million_usd=settings.nvidia_output_price_per_million_usd,
        )


@dataclass(frozen=True, slots=True)
class Alert:
    key: str
    text: str


@dataclass(frozen=True, slots=True)
class AlertOutcome:
    alert_key: str
    chat_id: str
    sent: bool
    error: str | None = None


def _iso_z(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _duration_text(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def detect_alerts(
    session_factory: sessionmaker[Session],
    *,
    policy: AlertPolicy,
    now: datetime | None = None,
) -> list[Alert]:
    """Evaluate the four Phase 7 conditions and return the currently active alerts."""
    timestamp = now or utcnow()
    alerts: list[Alert] = []

    with session_factory() as session:
        repos = Repositories.for_session(session)

        # 1. Source silent: enabled sources with no recent successful collection.
        for source in repos.sources.list_enabled():
            last_success = source.last_success_at
            if last_success is None:
                if source.last_error is None:
                    # Fresh source before its first fetch: not silent yet.
                    continue
                alerts.append(
                    Alert(
                        key=f"source_silent:{source.id}",
                        text=(
                            f"[ALERT] Source silent: {source.name} ({source.id}) "
                            f"has never fetched successfully.\nLast error: {source.last_error}"
                        ),
                    )
                )
                continue
            silent_for = (timestamp - last_success).total_seconds()
            if silent_for < policy.source_silent_seconds:
                continue
            error_line = f"\nLast error: {source.last_error}" if source.last_error else ""
            alerts.append(
                Alert(
                    key=f"source_silent:{source.id}",
                    text=(
                        f"[ALERT] Source silent: {source.name} ({source.id})\n"
                        f"Last success: {_iso_z(last_success)} "
                        f"({_duration_text(silent_for)} ago){error_line}"
                    ),
                )
            )

        # 2. Items failing: failed items fetched within the recent window.
        since = timestamp - timedelta(seconds=policy.items_failing_window_seconds)
        failed = repos.items.list_failed_since(since=since)
        if len(failed) >= policy.items_failing_threshold:
            latest = failed[:5]
            details = "\n".join(
                f"- #{item.id} ({item.source_id}): {item.last_error or 'no error message'}"
                for item in latest
            )
            more = (
                f"\n... and {len(failed) - len(latest)} more" if len(failed) > len(latest) else ""
            )
            alerts.append(
                Alert(
                    key="items_failing",
                    text=(
                        f"[ALERT] Items failing: {len(failed)} item(s) failed in the last "
                        f"{_duration_text(policy.items_failing_window_seconds)}.\n"
                        f"{details}{more}"
                    ),
                )
            )

        # 3. Queue growing: active pipeline items exceed count or age thresholds.
        queue_count, oldest_fetched_at = repos.items.active_queue_stats()
        oldest_age = (
            (timestamp - oldest_fetched_at).total_seconds()
            if oldest_fetched_at is not None
            else 0.0
        )
        if queue_count >= policy.queue_max_items or (
            oldest_fetched_at is not None and oldest_age >= policy.queue_max_age_seconds
        ):
            oldest_line = (
                f" oldest fetched: {_iso_z(oldest_fetched_at)} ({_duration_text(oldest_age)} ago)"
                if oldest_fetched_at is not None
                else ""
            )
            alerts.append(
                Alert(
                    key="queue_growing",
                    text=(
                        f"[ALERT] Queue growing: {queue_count} active item(s);{oldest_line}\n"
                        f"Thresholds: {policy.queue_max_items} items or "
                        f"{_duration_text(policy.queue_max_age_seconds)} old."
                    ),
                )
            )

        # 4. Daily AI spend limit reached (estimated from today's outputs tokens).
        day_start, next_day = utc_day_bounds(timestamp)
        tokens_in, tokens_out = repos.outputs.token_totals_between(start=day_start, end=next_day)
        spent = estimate_cost_usd(
            tokens_in,
            tokens_out,
            input_price_per_million_usd=policy.input_price_per_million_usd,
            output_price_per_million_usd=policy.output_price_per_million_usd,
        )
        if spent >= policy.daily_spend_limit_usd:
            alerts.append(
                Alert(
                    key=f"spend_limit_reached:{day_start.date().isoformat()}",
                    text=(
                        f"[ALERT] Daily AI spend limit reached: estimated ${spent:.6f} >= "
                        f"${policy.daily_spend_limit_usd:.6f} (UTC day resets at "
                        f"{_iso_z(next_day)})."
                    ),
                )
            )

    return alerts


def send_admin_alerts(
    session_factory: sessionmaker[Session],
    notifier: AdminNotifier,
    *,
    chat_ids: Sequence[int | str],
    policy: AlertPolicy,
    now: datetime | None = None,
    log: logging.Logger | None = None,
) -> list[AlertOutcome]:
    """Send active alerts to each admin chat, respecting persisted per-chat cooldowns."""
    logger_ = log or logger
    timestamp = now or utcnow()
    alerts = detect_alerts(session_factory, policy=policy, now=timestamp)
    if not alerts or not chat_ids:
        return []

    alert_keys = [alert.key for alert in alerts]
    with session_factory() as session:
        states = Repositories.for_session(session).alert_states.list_for_keys(alert_keys)
    last_sent = {(state.alert_key, state.chat_id): state.last_sent_at for state in states}

    outcomes: list[AlertOutcome] = []
    for alert in alerts:
        for raw_chat_id in chat_ids:
            chat_id = str(raw_chat_id)
            previous = last_sent.get((alert.key, chat_id))
            if previous is not None:
                elapsed = (timestamp - previous).total_seconds()
                if elapsed < policy.cooldown_seconds:
                    continue
            try:
                notifier.send_message(chat_id=chat_id, text=alert.text)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                logger_.warning(
                    "admin alert %s failed for chat %s: %s",
                    alert.key,
                    chat_id,
                    error,
                )
                outcomes.append(
                    AlertOutcome(alert_key=alert.key, chat_id=chat_id, sent=False, error=error)
                )
                continue
            with session_factory() as session, session.begin():
                Repositories.for_session(session).alert_states.mark_sent(
                    alert_key=alert.key,
                    chat_id=chat_id,
                    sent_at=timestamp,
                )
            logger_.info("admin alert %s sent to chat %s", alert.key, chat_id)
            outcomes.append(AlertOutcome(alert_key=alert.key, chat_id=chat_id, sent=True))
    return outcomes
