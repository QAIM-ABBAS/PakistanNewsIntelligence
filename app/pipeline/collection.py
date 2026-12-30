"""Collection: run source adapters, normalize items and save new ones.

One broken source never stops the others: every source is collected in its own
try/except and its error is stored on the `sources` row (`last_error`) so the
problem is visible without a crash.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import get_logger
from app.core.statuses import BodyOrigin
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.pipeline.stage import describe_error
from app.sources.base import RawItem, SourceAdapter
from app.sources.config import SourceConfig, enabled_sources
from app.sources.urls import InvalidURL, normalize_url

AdapterFactory = Callable[[SourceConfig], SourceAdapter]
DEFAULT_MAX_AGE_HOURS = 12.0


@dataclass(frozen=True, slots=True)
class SourceCollectionOutcome:
    source_id: str
    fetched: int = 0
    inserted: int = 0
    duplicates: int = 0
    skipped: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _PreparedItem:
    canonical_url: str
    title: str
    body: str | None
    body_origin: BodyOrigin
    published_at: datetime | None


def _upsert_source(repos: Repositories, config: SourceConfig) -> None:
    repos.sources.upsert(
        id=config.id,
        name=config.name,
        type=config.type,
        url=config.url,
        language=config.language,
        enabled=config.enabled,
        fetch_interval=config.fetch_interval_seconds,
        fetch_pages=config.fetch_pages,
    )


def sync_sources(session_factory: sessionmaker[Session], configs: Sequence[SourceConfig]) -> None:
    """Keep the `sources` table in step with `sources.yaml` (metadata only)."""
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        for config in configs:
            _upsert_source(repos, config)


def sync_source(session_factory: sessionmaker[Session], config: SourceConfig) -> None:
    with session_factory() as session, session.begin():
        _upsert_source(Repositories.for_session(session), config)


def _record_source_error(
    session_factory: sessionmaker[Session],
    source_id: str,
    error: str,
    log: logging.Logger,
) -> None:
    try:
        with session_factory() as session, session.begin():
            Repositories.for_session(session).sources.mark_error(source_id, error)
    except Exception as mark_exc:  # never let error bookkeeping stop other sources
        log.error("could not record error for source %s: %s", source_id, mark_exc)


def _to_utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _prepare_item(
    raw: RawItem,
    config: SourceConfig,
) -> tuple[_PreparedItem | None, str | None]:
    """Validate and canonicalize one raw item. Returns (item, skip_reason)."""
    try:
        canonical_url = normalize_url(raw.url)
    except InvalidURL as exc:
        return None, str(exc)
    title = " ".join(raw.title.split()) if isinstance(raw.title, str) else ""
    if not title:
        return None, "item has no title"
    text = raw.text.strip() if isinstance(raw.text, str) else ""
    body = text or None
    if not body:
        origin = BodyOrigin.NONE
    elif config.type == "playwright":
        origin = BodyOrigin.PAGE
    else:
        origin = BodyOrigin.FEED
    return (
        _PreparedItem(
            canonical_url=canonical_url,
            title=title,
            body=body,
            body_origin=origin,
            published_at=_to_utc(raw.published_at),
        ),
        None,
    )


def collect_source(
    session_factory: sessionmaker[Session],
    config: SourceConfig,
    adapter: SourceAdapter,
    *,
    now: datetime | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    config_version_id: int | None = None,
    logger: logging.Logger | None = None,
) -> SourceCollectionOutcome:
    """Fetch one source and store its new items; failures are recorded, not raised."""
    if max_age_hours <= 0:
        raise ValueError("max_age_hours must be > 0")
    log = logger or get_logger(__name__)
    effective_now = now or utcnow()
    sync_source(session_factory, config)

    try:
        raw_items = list(adapter.fetch_items())
    except Exception as exc:
        error = describe_error(exc)
        _record_source_error(session_factory, config.id, error, log)
        return SourceCollectionOutcome(source_id=config.id, error=error)

    fetched = len(raw_items)
    prepared: list[_PreparedItem] = []
    # if news is older than 12hrs we skip it.
    skipped = 0
    fetched_at_utc = _to_utc(effective_now) or utcnow()
    cutoff = fetched_at_utc - timedelta(hours=max_age_hours)
    for raw in raw_items:
        reference_time = _to_utc(raw.published_at) or fetched_at_utc
        if reference_time < cutoff:
            skipped += 1
            continue
        item, skip_reason = _prepare_item(raw, config)
        if item is None:
            skipped += 1
            log.warning("source %s: skipping item (%s)", config.id, skip_reason)
            continue
        prepared.append(item)

    try:
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            inserted = 0
            duplicates = 0
            for item in prepared:
                _, created = repos.items.insert_if_new(
                    source_id=config.id,
                    canonical_url=item.canonical_url,
                    title=item.title,
                    language=config.language,
                    body=item.body,
                    body_origin=item.body_origin,
                    published_at=item.published_at,
                    fetched_at=effective_now,
                    config_version_id=config_version_id,
                )
                if created:
                    inserted += 1
                else:
                    duplicates += 1
            repos.sources.mark_success(config.id, at=effective_now)
    except Exception as exc:
        error = describe_error(exc)
        _record_source_error(session_factory, config.id, error, log)
        return SourceCollectionOutcome(
            source_id=config.id,
            fetched=fetched,
            skipped=skipped,
            error=error,
        )

    log.info(
        "source %s: fetched=%d inserted=%d duplicates=%d skipped=%d",
        config.id,
        fetched,
        inserted,
        duplicates,
        skipped,
    )
    return SourceCollectionOutcome(
        source_id=config.id,
        fetched=fetched,
        inserted=inserted,
        duplicates=duplicates,
        skipped=skipped,
    )


def collect_sources(
    session_factory: sessionmaker[Session],
    configs: Sequence[SourceConfig],
    adapter_factory: AdapterFactory,
    *,
    now: datetime | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    config_version_id: int | None = None,
    logger: logging.Logger | None = None,
) -> list[SourceCollectionOutcome]:
    """Collect every enabled source, isolating failures per source."""
    log = logger or get_logger(__name__)
    effective_now = now or utcnow()
    sync_sources(session_factory, configs)
    outcomes: list[SourceCollectionOutcome] = []
    for config in enabled_sources(configs):
        try:
            adapter = adapter_factory(config)
            outcome = collect_source(
                session_factory,
                config,
                adapter,
                now=effective_now,
                max_age_hours=max_age_hours,
                config_version_id=config_version_id,
                logger=log,
            )
        except Exception as exc:
            error = describe_error(exc)
            _record_source_error(session_factory, config.id, error, log)
            outcome = SourceCollectionOutcome(source_id=config.id, error=error)
        if outcome.error:
            log.warning("source %s failed: %s", config.id, outcome.error)
        outcomes.append(outcome)
    return outcomes
