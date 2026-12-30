"""Integration test fixtures.

Uses TEST_DATABASE_URL when set (CI uses the pgvector service container).
Otherwise starts a temporary pip-installable PostgreSQL 18 + pgvector server
(embedded-postgres) so the suite runs without Docker.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.helpers import upgrade_head


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    external = os.environ.get("TEST_DATABASE_URL")
    if external:
        upgrade_head(external)
        yield external
        return

    from embedded_postgres import get_server

    base = (
        Path(tempfile.gettempdir())
        / "opencode"
        / f"pni-pytest-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    )
    pgdata = base / "pgdata"
    pgdata.mkdir(parents=True)
    try:
        with get_server(str(pgdata), cleanup_mode="delete") as server:
            url = server.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
            upgrade_head(url)
            yield url
    finally:
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    eng = sa.create_engine(database_url, pool_pre_ping=True)
    try:
        with eng.begin() as connection:
            connection.execute(
                sa.text(
                    "TRUNCATE TABLE approval_notifications, alert_states, publications, "
                    "outputs, item_history, items, sources, google_news_links, settings, "
                    "config_versions, prompt_versions, admins, audit_log, process_heartbeats, "
                    "pipeline_controls, manager_confirmations "
                    "RESTART IDENTITY CASCADE"
                )
            )
        yield eng
    finally:
        eng.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as db_session:
        yield db_session
