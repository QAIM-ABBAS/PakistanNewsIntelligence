"""Processor process entrypoint: run the Phase 3 extraction stage on new items."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import configure_logging, get_logger
from app.core.settings import Settings
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.db.session import make_engine, make_session_factory, wait_for_database
from app.extraction import WebPageExtractor, make_page_client
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import StageOutcome, run_stage_once
from app.pipeline.stage import Stage

POLL_SECONDS = 5.0


def _report_stuck_sending(log: logging.Logger, _settings: Settings, engine: Engine) -> None:
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        stuck = [item.id for item in Repositories.for_session(session).items.stuck_in_sending()]
    if stuck:
        log.warning(
            "items left in 'sending' need human review (never resent automatically): %s",
            stuck,
        )


def run_processor_loop(
    session_factory: sessionmaker[Session],
    stage: Stage,
    *,
    poll_seconds: float = POLL_SECONDS,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    max_cycles: int | None = None,
) -> None:
    """Drain due items for `stage`, then sleep; repeat until stopped or `max_cycles`."""
    log = logger or get_logger(__name__)
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        while True:
            try:
                outcome: StageOutcome | None = run_stage_once(session_factory, stage, now=clock())
            except SQLAlchemyError as exc:
                log.warning("processor cycle failed (database unavailable?): %s", exc)
                break
            if outcome is None:
                break
            if outcome.error:
                log.warning(
                    "stage %s failed for item %d (%s): %s",
                    outcome.stage,
                    outcome.item_id,
                    outcome.status.value,
                    outcome.error,
                )
            else:
                log.info(
                    "stage %s moved item %d -> %s",
                    outcome.stage,
                    outcome.item_id,
                    outcome.status.value,
                )
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        sleep(poll_seconds)


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.entrypoints.processor")
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        _report_stuck_sending(log, settings, engine)
        session_factory = make_session_factory(engine)
        with make_page_client(settings.extract_timeout_seconds) as client:
            extractor = WebPageExtractor(
                client,
                timeout=settings.extract_timeout_seconds,
                site_delay_seconds=settings.extract_site_delay_seconds,
            )
            stage = ExtractStage(extractor, min_chars=settings.extract_min_chars)
            log.info("processor started (extraction stage)")
            run_processor_loop(session_factory, stage, logger=log)
    except KeyboardInterrupt:
        log.info("processor stopped")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
