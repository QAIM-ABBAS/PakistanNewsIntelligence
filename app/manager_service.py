"""Phase M2 read-only manager service: monitoring facts from the database.

The manager bot handlers call this shared service layer; they never query the
database or apply business rules themselves. Every value returned here is read
from the database or the active runtime config snapshot.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Session, sessionmaker

from app.core.control_service import ControlState, collect_controls
from app.core.runtime_config import RuntimeConfig, load_runtime_config
from app.core.settings import Settings
from app.core.spend import estimate_cost_usd, utc_day_bounds
from app.core.statuses import ItemStatus
from app.db.models import ProcessHeartbeat, utcnow
from app.db.repositories import ACTIVE_QUEUE_STATUSES, Repositories

EXPECTED_PROCESSES: tuple[str, ...] = ("fetcher", "processor", "bot", "manager")
PROCESS_STALE_AFTER_SECONDS = 900.0
RECENT_FAILURES_LIMIT = 50
OPERATION_LIST_LIMIT = 200

_SECRET_FIELDS: tuple[tuple[str, str], ...] = (
    ("JINA_API_KEY", "jina_api_key"),
    ("NVIDIA_API_KEY", "nvidia_api_key"),
    ("TELEGRAM_BOT_TOKEN", "telegram_bot_token"),
    ("MANAGER_BOT_TOKEN", "manager_bot_token"),
    ("DATABASE_URL", "database_url"),
)


@dataclass(frozen=True, slots=True)
class ProcessHealth:
    process: str
    state: str  # running, error, stale or missing
    started_at: datetime | None
    last_seen_at: datetime | None
    last_cycle_at: datetime | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class QueueStatusCount:
    status: ItemStatus
    count: int


@dataclass(frozen=True, slots=True)
class SourceHealth:
    source_id: str
    name: str
    source_type: str
    enabled: bool
    last_success_at: datetime | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class RecentFailure:
    item_id: int
    source_id: str
    status: ItemStatus
    attempts: int
    last_error: str | None
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class TodayStats:
    day_start: datetime
    day_end: datetime
    posts: int
    tokens_in: int
    tokens_out: int
    estimated_cost_usd: Decimal
    daily_spend_limit_usd: Decimal
    input_price_per_million_usd: Decimal
    output_price_per_million_usd: Decimal


@dataclass(frozen=True, slots=True)
class AdminInfo:
    telegram_user_id: int
    role: str


@dataclass(frozen=True, slots=True)
class SecretStatus:
    name: str
    is_set: bool


@dataclass(frozen=True, slots=True)
class ItemSummary:
    item_id: int
    source_id: str
    title: str
    status: ItemStatus
    attempts: int
    last_error: str | None
    fetched_at: datetime
    importance: int | None
    category: str | None


@dataclass(frozen=True, slots=True)
class ManagerSnapshot:
    """All monitoring facts for one render, read from a consistent DB moment."""

    now: datetime
    runtime: RuntimeConfig
    processes: tuple[ProcessHealth, ...]
    queue_counts: tuple[QueueStatusCount, ...]
    sources: tuple[SourceHealth, ...]
    recent_failures: tuple[RecentFailure, ...]
    today: TodayStats
    admins: tuple[AdminInfo, ...]
    secrets: tuple[SecretStatus, ...]
    controls: tuple[ControlState, ...] = ()
    failed_items: tuple[ItemSummary, ...] = ()
    pending_approvals: tuple[ItemSummary, ...] = ()
    sending_items: tuple[ItemSummary, ...] = ()

    @property
    def active_queue_count(self) -> int:
        active = frozenset(ACTIVE_QUEUE_STATUSES)
        return sum(entry.count for entry in self.queue_counts if entry.status in active)

    def count_for(self, status: ItemStatus) -> int:
        return next((entry.count for entry in self.queue_counts if entry.status is status), 0)


def _process_health(
    heartbeats: dict[str, ProcessHeartbeat],
    *,
    now: datetime,
    stale_after_seconds: float = PROCESS_STALE_AFTER_SECONDS,
) -> tuple[ProcessHealth, ...]:
    ordered = list(EXPECTED_PROCESSES)
    ordered.extend(sorted(name for name in heartbeats if name not in EXPECTED_PROCESSES))
    health: list[ProcessHealth] = []
    for name in ordered:
        row = heartbeats.get(name)
        if row is None:
            health.append(
                ProcessHealth(
                    process=name,
                    state="missing",
                    started_at=None,
                    last_seen_at=None,
                    last_cycle_at=None,
                    last_error=None,
                )
            )
            continue
        state = "running"
        if row.status != "running":
            state = "error"
        elif (now - row.last_seen_at).total_seconds() > stale_after_seconds:
            state = "stale"
        health.append(
            ProcessHealth(
                process=name,
                state=state,
                started_at=row.started_at,
                last_seen_at=row.last_seen_at,
                last_cycle_at=row.last_cycle_at,
                last_error=row.last_error,
            )
        )
    return tuple(health)


def collect_manager_snapshot(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    *,
    now: datetime | Callable[[], datetime] | None = None,
) -> ManagerSnapshot:
    """Read process, queue, source, failure, today and config monitoring facts."""
    if callable(now):
        timestamp = now()
    else:
        timestamp = now or utcnow()
    runtime = load_runtime_config(session_factory, base_settings)
    day_start, day_end = utc_day_bounds(timestamp)
    with session_factory() as session:
        repos = Repositories.for_session(session)
        heartbeats = {row.process: row for row in repos.process_heartbeats.list_all()}
        processes = _process_health(heartbeats, now=timestamp)

        raw_counts = repos.items.count_by_status()
        queue_counts = tuple(
            QueueStatusCount(status=status, count=raw_counts.get(status, 0))
            for status in ItemStatus
        )

        sources = tuple(
            SourceHealth(
                source_id=row.id,
                name=row.name,
                source_type=row.type,
                enabled=row.enabled,
                last_success_at=row.last_success_at,
                last_error=row.last_error,
            )
            for row in repos.sources.list_all()
        )

        recent_failures = tuple(
            RecentFailure(
                item_id=row.id,
                source_id=row.source_id,
                status=row.status,
                attempts=row.attempts,
                last_error=row.last_error,
                fetched_at=row.fetched_at,
            )
            for row in repos.items.list_recent_failures(limit=RECENT_FAILURES_LIMIT)
        )

        posts = repos.publications.count_sent_between(start=day_start, end=day_end)
        tokens_in, tokens_out = repos.outputs.token_totals_between(start=day_start, end=day_end)
        cost = estimate_cost_usd(
            tokens_in,
            tokens_out,
            input_price_per_million_usd=runtime.settings.nvidia_input_price_per_million_usd,
            output_price_per_million_usd=runtime.settings.nvidia_output_price_per_million_usd,
        )
        today = TodayStats(
            day_start=day_start,
            day_end=day_end,
            posts=posts,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            estimated_cost_usd=cost,
            daily_spend_limit_usd=runtime.settings.ai_daily_spend_limit_usd,
            input_price_per_million_usd=runtime.settings.nvidia_input_price_per_million_usd,
            output_price_per_million_usd=runtime.settings.nvidia_output_price_per_million_usd,
        )

        admins = tuple(
            AdminInfo(telegram_user_id=row.telegram_user_id, role=row.role)
            for row in repos.admins.list_all()
        )

        def _summaries(status: ItemStatus) -> tuple[ItemSummary, ...]:
            return tuple(
                ItemSummary(
                    item_id=row.id,
                    source_id=row.source_id,
                    title=row.title,
                    status=row.status,
                    attempts=row.attempts,
                    last_error=row.last_error,
                    fetched_at=row.fetched_at,
                    importance=row.importance,
                    category=row.category,
                )
                for row in repos.items.list_by_status_page(status, limit=OPERATION_LIST_LIMIT)
            )

        failed_items = _summaries(ItemStatus.FAILED)
        pending_approvals = _summaries(ItemStatus.PENDING_APPROVAL)
        sending_items = _summaries(ItemStatus.SENDING)

    controls = collect_controls(session_factory)
    secrets = tuple(
        SecretStatus(
            name=env_name,
            is_set=bool(getattr(base_settings, field_name)),
        )
        for env_name, field_name in _SECRET_FIELDS
    )
    return ManagerSnapshot(
        now=timestamp,
        runtime=runtime,
        processes=processes,
        queue_counts=queue_counts,
        sources=sources,
        recent_failures=recent_failures,
        today=today,
        admins=admins,
        secrets=secrets,
        controls=controls,
        failed_items=failed_items,
        pending_approvals=pending_approvals,
        sending_items=sending_items,
    )
