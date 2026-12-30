"""Phase 7 backup/restore test: pg_dump + pg_restore into a scratch database."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import make_url
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.helpers import seed_item, seed_source


def _pg_tool(name: str) -> str:
    try:
        import embedded_postgres
    except ImportError:
        embedded_postgres = None
    if embedded_postgres is not None:
        executable = f"{name}.exe" if os.name == "nt" else name
        bundled = (
            Path(embedded_postgres.__file__).resolve().parent / "pginstall" / "bin" / executable
        )
        if bundled.exists():
            return str(bundled)
    found = shutil.which(name)
    if found:
        return found
    pytest.skip(f"{name} binary is not available in this environment")


def _libpq_url(database_url: str, database: str | None = None) -> str:
    url = make_url(database_url).set(drivername="postgresql")
    if database is not None:
        url = url.set(database=database)
    return url.render_as_string(hide_password=False)


def _sqlalchemy_url(database_url: str, database: str) -> str:
    return make_url(database_url).set(database=database).render_as_string(hide_password=False)


@pytest.mark.integration
def test_pg_dump_restores_into_scratch_database(
    database_url: str,
    session_factory: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    pg_dump = _pg_tool("pg_dump")
    pg_restore = _pg_tool("pg_restore")

    seed_source(session_factory)
    seed_item(
        session_factory,
        url="https://example.test/backup-1",
        title="خبر پشتیبان",
        fetched_at=None,
    )
    # Seed a second row that should survive dump+restore.
    seed_item(session_factory, url="https://example.test/backup-2", title="خبر دوم")

    dump_path = tmp_path / "pakistan_news.dump"
    dump_result = subprocess.run(
        [
            pg_dump,
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            f"--file={dump_path}",
            f"--dbname={_libpq_url(database_url)}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dump_result.returncode == 0, dump_result.stderr
    assert dump_path.exists() and dump_path.stat().st_size > 0

    scratch_name = f"pni_restore_{uuid.uuid4().hex[:10]}"
    admin_url = _sqlalchemy_url(database_url, "postgres")
    admin_engine = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    scratch_engine: sa.Engine | None = None
    try:
        with admin_engine.connect() as connection:
            connection.execute(sa.text(f'CREATE DATABASE "{scratch_name}"'))
        scratch_url = _sqlalchemy_url(database_url, scratch_name)
        restore_result = subprocess.run(
            [
                pg_restore,
                "--no-owner",
                "--no-privileges",
                "--exit-on-error",
                f"--dbname={_libpq_url(database_url, scratch_name)}",
                str(dump_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert restore_result.returncode == 0, restore_result.stderr

        scratch_engine = sa.create_engine(scratch_url)
        with scratch_engine.connect() as connection:
            titles = list(
                connection.execute(sa.text("SELECT title FROM items ORDER BY id")).scalars()
            )
            assert titles == ["خبر پشتیبان", "خبر دوم"]
            revision = connection.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert revision == "0008_operations"
            source_count = connection.execute(
                sa.text("SELECT count(*) FROM sources WHERE id = 'fake-fa'")
            ).scalar_one()
            assert source_count == 1
            history_count = connection.execute(
                sa.text("SELECT count(*) FROM item_history")
            ).scalar_one()
            assert history_count >= 2
            for table in ("pipeline_controls", "manager_confirmations"):
                restored_count = connection.execute(
                    sa.text(f"SELECT count(*) FROM {table}")
                ).scalar_one()
                assert restored_count == 0
            vector_extension = connection.execute(
                sa.text("SELECT count(*) FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one()
            assert vector_extension == 1
    finally:
        if scratch_engine is not None:
            scratch_engine.dispose()
        with admin_engine.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{scratch_name}" WITH (FORCE)'))
        admin_engine.dispose()
