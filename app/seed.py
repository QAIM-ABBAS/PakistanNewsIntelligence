"""Idempotent one-time seed of DB config from current files/env.

Run after migrations (`python -m app.seed`). Existing DB values are never
overwritten; secrets stay in `.env` and are not written to config snapshots.
"""

from __future__ import annotations

from app.core.config_service import seed_config
from app.core.logging import configure_logging, get_logger
from app.core.settings import Settings
from app.db.session import make_engine, make_session_factory, wait_for_database


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    log = get_logger("app.seed")
    engine = make_engine(settings.database_url)
    try:
        wait_for_database(engine, log)
        session_factory = make_session_factory(engine)
        version = seed_config(session_factory, settings)
        if version is None:
            log.info("config already seeded; existing DB config left unchanged")
        else:
            log.info("config seeded (config_version_id=%s)", version.id)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
