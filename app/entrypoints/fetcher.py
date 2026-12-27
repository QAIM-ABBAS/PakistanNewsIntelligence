"""Fetcher process entrypoint: poll enabled sources on their own intervals."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging, get_logger
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.pipeline.collection import AdapterFactory, collect_sources, sync_sources
from app.sources.config import SourceConfig, enabled_sources, load_sources_config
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
) -> None:
    """Collect each due source and wait `fetch_interval_seconds` before its next turn.

    Runs until interrupted (or `max_cycles` sweeps, used by tests). Each source
    is independent: a broken feed records an error and waits for its next
    interval while the others keep working.
    """
    log = logger or get_logger(__name__)
    enabled = enabled_sources(configs)
    if not enabled:
        log.warning("no enabled sources; fetcher is idle")
    by_id = {config.id: config for config in enabled}
    next_due = {config.id: clock() for config in enabled}
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        now = clock()
        due = [config for config in enabled if next_due[config.id] <= now]
        if due:
            try:
                outcomes = collect_sources(
                    session_factory, due, adapter_factory, now=now, logger=log
                )
            except SQLAlchemyError as exc:
                log.warning("collection cycle failed (database unavailable?): %s", exc)
            else:
                for outcome in outcomes:
                    interval = by_id[outcome.source_id].fetch_interval_seconds
                    next_due[outcome.source_id] = now + timedelta(seconds=interval)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(poll_seconds)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.fetcher")
    configs = load_sources_config(settings.sources_config_path)
    _log_configured_sources(log, configs)
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        session_factory = make_session_factory(engine)
        sync_sources(session_factory, configs)
        with make_http_client() as client:
            factory: AdapterFactory = partial(RSSAdapter, client=client)
            log.info("fetcher started")
            run_fetcher_loop(session_factory, configs, factory, logger=log)
    except KeyboardInterrupt:
        log.info("fetcher stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
