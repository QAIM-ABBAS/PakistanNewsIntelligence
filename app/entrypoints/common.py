"""Shared skeleton loop for the three long-running processes (Phase 1)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.core.logging import configure_logging, get_logger
from app.core.settings import Settings
from app.db.session import check_database, make_engine, wait_for_database

ReadyHook = Callable[[logging.Logger, Settings, Engine], None]


def run_skeleton(
    name: str,
    *,
    on_ready: ReadyHook | None = None,
    interval_seconds: float = 60.0,
) -> None:
    """Configure logging, wait for PostgreSQL, then sleep until the process is stopped.

    Phase 1 has no real workers yet. Later phases replace the sleeping loop with
    the actual fetcher/processor/bot work while keeping this startup sequence.
    """
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger(f"app.entrypoints.{name}")
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        if on_ready is not None:
            on_ready(log, settings, engine)
        log.info("%s started (Phase 1 skeleton; waiting until stopped)", name)
        while True:
            time.sleep(interval_seconds)
            try:
                check_database(engine)
                log.debug("%s heartbeat: database ok", name)
            except SQLAlchemyError as exc:
                log.warning("%s heartbeat: database unavailable: %s", name, exc)
    except KeyboardInterrupt:
        log.info("%s stopped", name)
    finally:
        engine.dispose()
