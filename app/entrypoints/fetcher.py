"""Fetcher process entrypoint: poll enabled sources on their own intervals."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_service import (
    record_process_heartbeat,
    start_process_heartbeat,
)
from app.core.control_service import load_paused_controls
from app.core.controls import ControlKey, is_effectively_paused
from app.core.logging import configure_logging, get_logger
from app.core.runtime_config import RuntimeConfig, load_runtime_config
from app.core.settings import Settings
from app.db.cache import GoogleNewsLinkCache
from app.db.models import utcnow
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.pipeline.collection import (
    DEFAULT_MAX_AGE_HOURS,
    AdapterFactory,
    collect_sources,
    sync_sources,
)
from app.sources.config import SourceConfig, enabled_sources
from app.sources.google_news import GoogleNewsAdapter
from app.sources.playwright import PlaywrightAdapter
from app.sources.rss import RSSAdapter, make_http_client

POLL_SECONDS = 5.0


def _log_configured_sources(log: logging.Logger, configs: list[SourceConfig]) -> None:
    enabled = enabled_sources(configs)
    disabled = [config.id for config in configs if not config.enabled]
    suffix = f"; disabled: {', '.join(disabled)}" if disabled else ""
    log.info(
        "sources config: %d configured, %d enabled (%s)%s",
        len(configs),
        len(enabled),
        ", ".join(config.id for config in enabled),
        suffix,
    )


def run_fetcher_loop(
    session_factory: sessionmaker[Session],
    configs: list[SourceConfig],
    adapter_factory: AdapterFactory,
    *,
    poll_seconds: float = POLL_SECONDS,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    max_cycles: int | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    config_loader: Callable[[], RuntimeConfig] | None = None,
    after_cycle: Callable[[datetime, str | None], None] | None = None,
) -> None:
    """Collect each due source and wait `fetch_interval_seconds` before its next turn.

    Runs until interrupted (or `max_cycles` sweeps, used by tests). Each source
    is independent: a broken feed records an error and waits for its next
    interval while the others keep working. With `config_loader`, the active DB
    snapshot (sources, max age, config version) is reloaded on every cycle.
    """
    log = logger or get_logger(__name__)
    cycles = 0
    if config_loader is None:
        enabled = enabled_sources(configs)
        if not enabled:
            log.warning("no enabled sources; fetcher is idle")
        by_id = {config.id: config for config in enabled}
        next_due = {config.id: clock() for config in enabled}
        while max_cycles is None or cycles < max_cycles:
            now = clock()
            error_text: str | None = None
            due = [config for config in enabled if next_due[config.id] <= now]
            if due:
                try:
                    outcomes = collect_sources(
                        session_factory,
                        due,
                        adapter_factory,
                        now=now,
                        max_age_hours=max_age_hours,
                        logger=log,
                    )
                except SQLAlchemyError as exc:
                    log.warning("collection cycle failed (database unavailable?): %s", exc)
                    error_text = f"{type(exc).__name__}: {exc}"
                else:
                    for outcome in outcomes:
                        interval = by_id[outcome.source_id].fetch_interval_seconds
                        next_due[outcome.source_id] = now + timedelta(seconds=interval)
            cycles += 1
            if after_cycle is not None:
                after_cycle(now, error_text)
            if max_cycles is not None and cycles >= max_cycles:
                break
            sleep(poll_seconds)
        return

    next_due_reload: dict[str, datetime] = {}
    warned_empty = False
    while max_cycles is None or cycles < max_cycles:
        now = clock()
        error_text = None
        runtime: RuntimeConfig | None = None
        paused_controls: frozenset[str] = frozenset()
        try:
            runtime = config_loader()
            paused_controls = load_paused_controls(session_factory)
        except Exception as exc:
            log.warning("could not load runtime config: %s", exc)
            error_text = f"{type(exc).__name__}: {exc}"
        if runtime is not None:
            enabled = enabled_sources(runtime.sources)
            if not enabled and not warned_empty:
                log.warning("no enabled sources; fetcher is idle")
                warned_empty = True
            by_id = {config.id: config for config in enabled}
            next_due_reload = {
                source_id: due_at
                for source_id, due_at in next_due_reload.items()
                if source_id in by_id
            }
            for config in enabled:
                next_due_reload.setdefault(config.id, now)
            if is_effectively_paused(paused_controls, ControlKey.FETCH.value):
                due = []
            else:
                due = [config for config in enabled if next_due_reload[config.id] <= now]
            if due:
                try:
                    outcomes = collect_sources(
                        session_factory,
                        due,
                        adapter_factory,
                        now=now,
                        max_age_hours=runtime.settings.collection_max_age_hours,
                        config_version_id=runtime.version_id,
                        logger=log,
                    )
                except SQLAlchemyError as exc:
                    log.warning("collection cycle failed (database unavailable?): %s", exc)
                    error_text = f"{type(exc).__name__}: {exc}"
                else:
                    for outcome in outcomes:
                        interval = by_id[outcome.source_id].fetch_interval_seconds
                        next_due_reload[outcome.source_id] = now + timedelta(seconds=interval)
        cycles += 1
        if after_cycle is not None:
            after_cycle(now, error_text)
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(poll_seconds)


def make_adapter_factory(
    client: httpx.Client, session_factory: sessionmaker[Session]
) -> AdapterFactory:
    """Build the source-type dispatch (RSS, opt-in Google News, Playwright)."""
    google_cache = GoogleNewsLinkCache(session_factory)

    def build(config: SourceConfig) -> RSSAdapter | GoogleNewsAdapter | PlaywrightAdapter:
        if config.type == "google_news":
            return GoogleNewsAdapter(config, client=client, cache=google_cache)
        if config.type == "playwright":
            return PlaywrightAdapter(config, client=client)
        return RSSAdapter(config, client=client)

    return build


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.fetcher")
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        session_factory = make_session_factory(engine)
        start_process_heartbeat(session_factory, "fetcher")
        current_log_level = [settings.log_level]

        def load_config() -> RuntimeConfig:
            runtime = load_runtime_config(session_factory, settings)
            if runtime.settings.log_level != current_log_level[0]:
                configure_logging(runtime.settings.log_level)
                current_log_level[0] = runtime.settings.log_level
            return runtime

        initial = load_config()
        _log_configured_sources(log, list(initial.sources))
        sync_sources(session_factory, initial.sources)

        def after_cycle(now: datetime, error: str | None) -> None:
            try:
                record_process_heartbeat(
                    session_factory,
                    "fetcher",
                    at=now,
                    status="running" if error is None else "error",
                    error=error,
                )
            except Exception as exc:
                log.warning("could not record fetcher heartbeat: %s", exc)

        with make_http_client() as client:
            factory = make_adapter_factory(client, session_factory)
            log.info("fetcher started")
            run_fetcher_loop(
                session_factory,
                list(initial.sources),
                factory,
                logger=log,
                max_age_hours=initial.settings.collection_max_age_hours,
                config_loader=load_config,
                after_cycle=after_cycle,
            )
    except KeyboardInterrupt:
        log.info("fetcher stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
