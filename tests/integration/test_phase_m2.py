"""Phase M2: manager bot read-only monitoring and access control."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_service import (
    record_process_heartbeat,
    seed_config,
    set_setting,
    start_process_heartbeat,
)
from app.core.settings import Settings
from app.core.statuses import ItemStatus
from app.db.models import Item, Output, ProcessHeartbeat, Publication, Source
from app.db.repositories import Repositories
from app.entrypoints import manager as manager_module
from app.entrypoints.manager import (
    make_callback_handler,
    make_start_handler,
    run_manager_heartbeat_loop,
)
from app.manager_service import collect_manager_snapshot
from app.manager_views import (
    MANAGER_MENU_CALLBACK,
    MANAGER_NOOP_CALLBACK,
    MANAGER_VIEW_KEYS,
    parse_manager_callback,
    render_screen,
    view_callback,
)
from app.sources.config import SourceConfig
from tests.integration.helpers import NOW, seed_item, seed_source

ROOT = Path(__file__).resolve().parents[2]
TEST_DB_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": TEST_DB_URL,
        "sources_config_path": ROOT / "config" / "sources.yaml",
        "filters_config_path": ROOT / "config" / "filters.yaml",
        "telegram_owner_ids": [101],
        "telegram_approver_ids": [101, 202],
        "telegram_admin_chat_ids": [101],
        "telegram_bot_token": "bot-secret-value",
        "manager_bot_token": "manager-secret-value",
        "jina_api_key": "jina-secret-value",
        "nvidia_api_key": "nvidia-secret-value",
        "telegram_channel_id": "chan-a",
        "nvidia_scoring_model": "score-original",
        "nvidia_writing_model": "write-original",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _other_source(source_id: str = "bad-fa") -> SourceConfig:
    return SourceConfig(
        id=source_id,
        name="Bad News",
        type="rss",
        url=f"https://{source_id}.test/rss",
        language="en",
        enabled=True,
        fetch_interval_seconds=300,
    )


def test_manager_snapshot_and_screens_match_database(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    now = NOW + timedelta(hours=3)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)

    seed_source(session_factory)
    seed_source(session_factory, _other_source())
    seed_config(session_factory, base)

    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        repos.sources.mark_success("fake-fa", at=now - timedelta(minutes=10))
        repos.sources.mark_error("fake-fa", error="timeout while fetching")
        repos.sources.mark_success("bad-fa", at=now - timedelta(hours=2))

    start_process_heartbeat(session_factory, "fetcher", at=now - timedelta(hours=1))
    record_process_heartbeat(
        session_factory,
        "fetcher",
        at=now - timedelta(seconds=10),
        status="running",
    )
    start_process_heartbeat(session_factory, "processor", at=now - timedelta(minutes=5))
    record_process_heartbeat(
        session_factory,
        "processor",
        at=now - timedelta(seconds=20),
        status="error",
        error="database down",
    )
    start_process_heartbeat(session_factory, "bot", at=now - timedelta(minutes=30))

    seed_item(
        session_factory,
        url="https://example.test/new-ok",
        status=ItemStatus.NEW,
        fetched_at=now - timedelta(minutes=1),
    )
    retry_item = seed_item(
        session_factory,
        url="https://example.test/retry",
        status=ItemStatus.NEW,
        fetched_at=now - timedelta(minutes=5),
    )
    failed_item = seed_item(
        session_factory,
        url="https://example.test/failed",
        status=ItemStatus.NEW,
        fetched_at=now - timedelta(minutes=10),
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        retry_row = repos.items.get(retry_item.id)
        failed_row = repos.items.get(failed_item.id)
        assert retry_row is not None and failed_row is not None
        repos.items.record_failure(retry_row, "temporary timeout", now=now, permanent=False)
        repos.items.record_failure(failed_row, "permanent parse error", now=now, permanent=True)

    seed_item(
        session_factory,
        url="https://example.test/extracted",
        status=ItemStatus.EXTRACTED,
        fetched_at=now - timedelta(minutes=6),
    )
    seed_item(
        session_factory,
        url="https://example.test/ready",
        status=ItemStatus.READY,
        fetched_at=now - timedelta(minutes=11),
    )
    pub_today = seed_item(
        session_factory,
        url="https://example.test/pub-today",
        status=ItemStatus.PUBLISHED,
        fetched_at=now - timedelta(hours=3),
    )
    pub_old = seed_item(
        session_factory,
        url="https://example.test/pub-old",
        status=ItemStatus.PUBLISHED,
        fetched_at=now - timedelta(days=1, hours=2),
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        output_today = repos.outputs.create(
            item_id=pub_today.id,
            title_text="Today",
            body_text="Body",
            model="fake-model",
            prompt_version="writing-v1",
            tokens_in=1000,
            tokens_out=500,
            created_at=now - timedelta(hours=2),
        )
        output_old = repos.outputs.create(
            item_id=pub_old.id,
            title_text="Old",
            body_text="Body",
            model="fake-model",
            prompt_version="writing-v1",
            tokens_in=2000,
            tokens_out=1000,
            created_at=now - timedelta(days=1),
        )
        publication_today = repos.publications.create_placeholder(
            output_id=output_today.id, channel="chan-a", approved_by="101"
        )
        repos.publications.mark_sent(
            publication_today, message_id="m1", sent_at=now - timedelta(hours=1)
        )
        publication_old = repos.publications.create_placeholder(
            output_id=output_old.id, channel="chan-a", approved_by="101"
        )
        repos.publications.mark_sent(
            publication_old, message_id="m2", sent_at=now - timedelta(days=1, hours=1)
        )

    snapshot = collect_manager_snapshot(session_factory, base, now=now)

    assert snapshot.runtime.version_id is not None
    states = {process.process: process.state for process in snapshot.processes}
    assert states == {
        "fetcher": "running",
        "processor": "error",
        "bot": "stale",
        "manager": "missing",
    }
    processor = next(process for process in snapshot.processes if process.process == "processor")
    assert processor.last_error == "database down"
    # Active queue excludes failed and published side/terminal states.
    assert snapshot.active_queue_count == 4
    assert snapshot.count_for(ItemStatus.FAILED) == 1
    assert snapshot.count_for(ItemStatus.SENDING) == 0

    with session_factory() as session:
        db_counts = {
            status: int(count)
            for status, count in session.execute(
                select(Item.status, func.count(Item.id)).group_by(Item.status)
            ).all()
        }
        assert {
            entry.status: entry.count for entry in snapshot.queue_counts if entry.count
        } == db_counts

        source_rows = list(session.scalars(select(Source).order_by(Source.id)))
        assert [
            (
                source.source_id,
                source.name,
                source.enabled,
                source.last_success_at,
                source.last_error,
            )
            for source in snapshot.sources
        ] == [
            (row.id, row.name, row.enabled, row.last_success_at, row.last_error)
            for row in source_rows
        ]
        assert snapshot.sources[0].source_id == "bad-fa"
        assert snapshot.sources[1].last_error == "timeout while fetching"

        db_failures = list(
            session.scalars(
                select(Item)
                .where(or_(Item.status == ItemStatus.FAILED, Item.last_error.is_not(None)))
                .order_by(Item.fetched_at.desc(), Item.id.desc())
                .limit(50)
            )
        )
        assert [
            (entry.item_id, entry.status, entry.attempts, entry.last_error)
            for entry in snapshot.recent_failures
        ] == [(row.id, row.status, row.attempts, row.last_error) for row in db_failures]
        assert [entry.item_id for entry in snapshot.recent_failures] == [
            retry_item.id,
            failed_item.id,
        ]

        db_posts = int(
            session.scalar(
                select(func.count(Publication.id)).where(
                    Publication.sent_at.is_not(None),
                    Publication.sent_at >= day_start,
                    Publication.sent_at < day_end,
                )
            )
            or 0
        )
        assert snapshot.today.posts == db_posts == 1
        db_tokens = session.execute(
            select(
                func.coalesce(func.sum(Output.tokens_in), 0),
                func.coalesce(func.sum(Output.tokens_out), 0),
            ).where(Output.created_at >= day_start, Output.created_at < day_end)
        ).one()
        assert (
            (snapshot.today.tokens_in, snapshot.today.tokens_out)
            == (
                int(db_tokens[0]),
                int(db_tokens[1]),
            )
            == (1000, 500)
        )
        assert snapshot.today.estimated_cost_usd == Decimal("0.0005")
        assert snapshot.today.daily_spend_limit_usd == Decimal("1.00")

        db_admins = [
            (row.telegram_user_id, row.role)
            for row in Repositories.for_session(session).admins.list_all()
        ]
        assert [(row.telegram_user_id, row.role) for row in snapshot.admins] == db_admins
        assert db_admins == [(101, "owner"), (202, "approver")]

    assert {secret.name: secret.is_set for secret in snapshot.secrets} == {
        "JINA_API_KEY": True,
        "NVIDIA_API_KEY": True,
        "TELEGRAM_BOT_TOKEN": True,
        "MANAGER_BOT_TOKEN": True,
        "DATABASE_URL": True,
    }

    screens = {view: render_screen(snapshot, view, 0) for view in MANAGER_VIEW_KEYS}
    status_text = screens["status"].text
    assert "fetcher: running / فعال" in status_text
    assert "processor: error / خطا" in status_text
    assert "database down" in status_text
    assert "bot: stale / قدیمی" in status_text
    assert "manager: missing / ناموجود" in status_text
    assert "Today's posts: 1" in status_text
    assert "$0.000500" in status_text
    assert f"#{snapshot.runtime.version_id}" in status_text

    queue_text = screens["queue"].text
    assert "new / جدید: 2" in queue_text
    assert "failed / ناموفق: 1" in queue_text
    assert "published / منتشرشده: 2" in queue_text

    sources_text = screens["sources"].text
    assert "bad-fa" in sources_text and "fake-fa" in sources_text
    assert "timeout while fetching" in sources_text
    assert "Last success" in sources_text

    logs_text = screens["logs"].text
    assert f"#{retry_item.id}" in logs_text and "temporary timeout" in logs_text
    assert f"#{failed_item.id}" in logs_text and "permanent parse error" in logs_text

    stats_text = screens["stats"].text
    assert "Today's posts: 1" in stats_text
    assert "Tokens in: 1000" in stats_text
    assert "Tokens out: 500" in stats_text
    assert "$0.000500" in stats_text
    assert "$1.000000" in stats_text

    assert "JINA_API_KEY: set / تنظیم‌شده" in screens["ai"].text
    assert "NVIDIA_API_KEY: set / تنظیم‌شده" in screens["ai"].text
    assert "score-original" in screens["ai"].text
    assert "write-original" in screens["ai"].text
    assert "chan-a" in screens["publishing"].text
    assert "TELEGRAM_BOT_TOKEN: set / تنظیم‌شده" in screens["publishing"].text
    assert "101" in screens["users"].text and "202" in screens["users"].text
    assert "scoring-v1" in screens["prompts"].text
    assert "writing-v1" in screens["prompts"].text
    assert "min_relevance" in screens["filters"].text
    assert "Process health" in screens["system"].text

    for screen in screens.values():
        for secret_value in (
            "bot-secret-value",
            "manager-secret-value",
            "jina-secret-value",
            "nvidia-secret-value",
            "news:news@localhost",
        ):
            assert secret_value not in screen.text
        assert screen.rows[-1][0].callback_data == MANAGER_MENU_CALLBACK

    # Every screen page has a Back button; menu callbacks are valid routes.
    for view in MANAGER_VIEW_KEYS:
        assert parse_manager_callback(view_callback(view)) == (view, 0)
    assert screens["status"].rows[-1][0].text == "« بازگشت / Back"


def test_manager_pagination_for_sources_and_recent_failures(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    for index in range(7):
        seed_source(session_factory, _other_source(f"src-{index:02d}"))
    for index in range(7):
        item = seed_item(
            session_factory,
            url=f"https://example.test/failure-{index}",
            status=ItemStatus.FAILED,
            fetched_at=NOW + timedelta(minutes=index),
        )
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            row = repos.items.get(item.id)
            assert row is not None
            repos.items.record_failure(row, f"failure {index}", now=NOW, permanent=True)

    snapshot = collect_manager_snapshot(session_factory, base, now=NOW + timedelta(hours=1))
    source_page_1 = render_screen(snapshot, "sources", 0)
    source_page_2 = render_screen(snapshot, "sources", 1)
    assert "src-00" in source_page_1.text
    assert "src-04" in source_page_1.text
    assert "src-05" not in source_page_1.text
    assert "src-05" in source_page_2.text
    assert "src-06" in source_page_2.text
    assert any(
        button.callback_data == "mgr:view:sources:1" for row in source_page_1.rows for button in row
    )
    assert any(
        button.callback_data == "mgr:view:sources:0" for row in source_page_2.rows for button in row
    )
    assert any(
        button.callback_data == MANAGER_NOOP_CALLBACK
        for row in source_page_1.rows
        for button in row
    )

    logs_page_1 = render_screen(snapshot, "logs", 0)
    logs_page_2 = render_screen(snapshot, "logs", 1)
    assert all(f"#{snapshot.recent_failures[i].item_id}" in logs_page_1.text for i in range(5))
    assert f"#{snapshot.recent_failures[5].item_id}" not in logs_page_1.text
    assert f"#{snapshot.recent_failures[5].item_id}" in logs_page_2.text
    assert f"#{snapshot.recent_failures[6].item_id}" in logs_page_2.text
    assert any(
        button.callback_data == "mgr:view:logs:1" for row in logs_page_1.rows for button in row
    )
    # Out-of-range pages clamp to the last page.
    clamped = render_screen(snapshot, "logs", 99)
    assert "page 2/2" in clamped.text


def test_manager_reads_updated_db_config_without_restart(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings(nvidia_scoring_model="old/score", nvidia_writing_model="old/write")
    initial = seed_config(session_factory, base)
    assert initial is not None
    first = collect_manager_snapshot(session_factory, base, now=NOW)
    assert first.runtime.version_id == initial.id
    first_ai = render_screen(first, "ai").text
    assert "old/score" in first_ai
    assert "old/write" in first_ai

    new_version = set_setting(
        session_factory,
        "NVIDIA_SCORING_MODEL",
        "new/score",
        actor="owner:101",
        base_settings=base,
    )
    latest_version = set_setting(
        session_factory,
        "PUBLISHING_MODE",
        "auto",
        actor="owner:101",
        base_settings=base,
    )
    second = collect_manager_snapshot(session_factory, base, now=NOW)
    assert second.runtime.version_id == latest_version.id
    assert second.runtime.version_id != initial.id
    assert latest_version.id != new_version.id
    assert "new/score" in render_screen(second, "ai").text
    assert "old/score" not in render_screen(second, "ai").text
    publishing = render_screen(second, "publishing").text
    assert "Publishing mode: auto" in publishing
    assert "old/score" in first_ai  # prior snapshot view unaffected


def test_manager_shows_missing_secrets_without_values(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings(
        jina_api_key=None,
        nvidia_api_key=None,
        telegram_bot_token=None,
        manager_bot_token=None,
    )
    snapshot = collect_manager_snapshot(session_factory, base, now=NOW)
    assert {secret.name: secret.is_set for secret in snapshot.secrets} == {
        "JINA_API_KEY": False,
        "NVIDIA_API_KEY": False,
        "TELEGRAM_BOT_TOKEN": False,
        "MANAGER_BOT_TOKEN": False,
        "DATABASE_URL": True,
    }
    for view in ("ai", "publishing", "system"):
        text = render_screen(snapshot, view).text
        assert "missing / تنظیم‌نشده" in text
        assert "None" not in text


def test_manager_heartbeat_loop_records_running_and_error(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _settings()
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    asyncio.run(
        run_manager_heartbeat_loop(
            session_factory,
            base,
            max_cycles=1,
            clock=lambda: NOW,
            sleep=fake_sleep,
            logger=logging.getLogger("test.m2.manager.loop"),
        )
    )
    with session_factory() as session:
        row = session.get(ProcessHeartbeat, "manager")
        assert row is not None
        assert row.status == "running"
        assert row.last_seen_at == NOW
        assert row.last_cycle_at == NOW
        assert row.last_error is None
    assert sleep_calls == []

    def broken_config(*args: object, **kwargs: object) -> None:
        raise RuntimeError("config load failed")

    monkeypatch.setattr(manager_module, "load_runtime_config", broken_config)
    later = NOW + timedelta(minutes=1)
    asyncio.run(
        run_manager_heartbeat_loop(
            session_factory,
            base,
            max_cycles=1,
            clock=lambda: later,
            sleep=fake_sleep,
            logger=logging.getLogger("test.m2.manager.loop"),
        )
    )
    with session_factory() as session:
        row = session.get(ProcessHeartbeat, "manager")
        assert row is not None
        assert row.status == "error"
        assert row.last_seen_at == later
        assert row.last_error is not None and "config load failed" in row.last_error


def test_unlisted_user_gets_nothing_from_real_dispatcher_handlers(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _settings()

    def fail_snapshot(*args: object, **kwargs: object) -> None:
        raise AssertionError("unlisted/private checks must happen before database access")

    monkeypatch.setattr(manager_module, "collect_manager_snapshot", fail_snapshot)
    sent: list[str] = []

    async def answer(text: str, **kwargs: object) -> None:
        sent.append(text)

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=999),
        chat=SimpleNamespace(id=999, type="private"),
        answer=answer,
    )
    asyncio.run(make_start_handler([101])(message))  # type: ignore[arg-type]
    assert sent == []

    answers: list[str | None] = []
    edits: list[str] = []

    async def cb_answer(text: str | None = None, **kwargs: object) -> None:
        answers.append(text)

    async def cb_edit(text: str, **kwargs: object) -> None:
        edits.append(text)

    callback = SimpleNamespace(
        data="mgr:view:status:0",
        from_user=SimpleNamespace(id=999),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=999, type="private"),
            edit_text=cb_edit,
        ),
        answer=cb_answer,
    )
    handler = make_callback_handler(session_factory, base, [101])
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert answers == []
    assert edits == []
    assert sent == []
