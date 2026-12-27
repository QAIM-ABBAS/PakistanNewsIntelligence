"""Processor process entrypoint (automatic stages are wired to real providers in later phases)."""

from __future__ import annotations

import logging

from sqlalchemy import Engine

from app.core.settings import Settings
from app.db.repositories import Repositories
from app.db.session import make_session_factory
from app.entrypoints.common import run_skeleton


def _report_stuck_sending(log: logging.Logger, _settings: Settings, engine: Engine) -> None:
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        stuck = [item.id for item in Repositories.for_session(session).items.stuck_in_sending()]
    if stuck:
        log.warning(
            "items left in 'sending' need human review (never resent automatically): %s",
            stuck,
        )


def main() -> None:
    run_skeleton("processor", on_ready=_report_stuck_sending)


if __name__ == "__main__":
    main()
