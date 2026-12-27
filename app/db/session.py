"""Engine/session helpers. Repositories are the only code that queries domain tables."""

from __future__ import annotations

import logging
import time

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker


def make_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False keeps loaded values (and statuses) readable after commit.
    return sessionmaker(bind=engine, expire_on_commit=False)


def check_database(engine: Engine) -> None:
    """Raise if the database is not reachable."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def wait_for_database(
    engine: Engine,
    logger: logging.Logger,
    *,
    attempts: int = 30,
    delay_seconds: float = 2.0,
) -> None:
    """Wait until the database answers `SELECT 1` (for slow container starts)."""
    for attempt in range(1, attempts + 1):
        try:
            check_database(engine)
            return
        except SQLAlchemyError as exc:
            if attempt == attempts:
                raise
            logger.warning("database not ready (attempt %d/%d): %s", attempt, attempts, exc)
            time.sleep(delay_seconds)
