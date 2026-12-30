"""Phase M3: manager operations, pause controls, history and no-double-post safety."""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.config_service import seed_config, set_setting
from app.core.control_service import (
    collect_controls,
    load_paused_controls,
    set_control_paused,
    toggle_control_paused,
)
from app.core.publishing import PublishingMode
from app.core.runtime_config import load_runtime_config
from app.core.settings import Settings
from app.core.statuses import ItemStatus
from app.db.models import AuditLog, Publication
from app.db.repositories import Repositories
from app.entrypoints import fetcher
from app.entrypoints.bot import run_bot_cycle
from app.entrypoints.manager import make_callback_handler
from app.manager_operations import (
    CONFIRM_DROP,
    CONFIRM_MARK_SENT,
    CONFIRM_RESEND,
    OperationError,
    approve_draft,
    cancel_confirmation,
    collect_item_detail,
    consume_confirmation,
    drop_failed_item,
    mark_sending_sent,
    prepare_item_confirmation,
    reject_draft,
    resend_sending_item,
    retry_failed_item,
)
from app.manager_views import (
    confirm_callback,
    item_action_callback,
    item_callback,
    render_confirm_screen,
    render_item_screen,
    view_callback,
)
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import run_automatic_stages, run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.write import WriteStage
from app.publishing.fake import FakeDraftNotifier, FakePublisher
from app.sources.config import SourceConfig
from tests.integration.helpers import NOW, seed_item, seed_source

ROOT = Path(__file__).resolve().parents[2]
TEST_DB_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"
OWNER = "owner:101"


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


def _seed_ready_direct(
    session_factory: sessionmaker[Session],
    *,
    url: str = "https://example.test/m3-ready-direct",
    title: str = "خبر آزمایشی پاکستان",
) -> int:
    item = seed_item(
        session_factory,
        url=url,
        title=title,
        body="متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        Repositories.for_session(session).outputs.create(
            item_id=item.id,
            title_text=title,
            body_text="خلاصه آزمایشی",
            model="fake-model",
            prompt_version="writing-v1",
            tokens_in=10,
            tokens_out=5,
            created_at=NOW,
        )
    return item.id


def _seed_ready_item(
    session_factory: sessionmaker[Session],
    *,
    url: str = "https://example.test/m3-ready",
    title: str = "خبر آزمایشی پاکستان",
    body: str = "متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
) -> int:
    item = seed_item(
        session_factory,
        url=url,
        title=title,
        body=body,
        fetched_at=NOW,
    )
    outcomes = run_automatic_stages(
        session_factory,
        ai=FakeAIProvider(),
        stages=(ExtractStage(), DedupeStage(), SelectStage(), WriteStage()),
        now=NOW,
    )
    assert outcomes and all(outcome.error is None for outcome in outcomes)
    return item.id


def _seed_sending_item(
    session_factory: sessionmaker[Session],
    *,
    url: str = "https://example.test/m3-sending",
    channel: str = "chan-a",
) -> int:
    slug = url.rsplit("/", 1)[-1]
    item_id = _seed_ready_direct(
        session_factory,
        url=url,
        title=f"ارسال گیرکرده {slug}",
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        assert item is not None
        output = repos.outputs.get_summary_for_item(item_id)
        assert output is not None
        repos.publications.create_placeholder(
            output_id=output.id, channel=channel, approved_by="101"
        )
        repos.items.transition(
            item,
            ItemStatus.APPROVED,
            actor="test",
            action="test.approved",
            at=NOW,
        )
        repos.items.transition(
            item,
            ItemStatus.SENDING,
            actor="bot",
            action="send.started",
            details={"channel": channel},
            at=NOW,
        )
    return item_id


def _fail_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    error: str,
) -> None:
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.get(item_id)
        assert item is not None
        repos.items.record_failure(
            item,
            error,
            now=NOW,
            permanent=True,
            actor="processor",
        )


def test_pause_resume_controls_are_audited_and_enforced_across_stages(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _settings()
    seed_source(session_factory)
    seed_config(session_factory, base)
    assert all(not state.paused for state in collect_controls(session_factory))

    change = set_control_paused(
        session_factory,
        "extract",
        True,
        actor=OWNER,
        now=NOW,
        note="maintenance",
    )
    assert change.changed and change.paused and change.old_paused is False
    assert load_paused_controls(session_factory) == frozenset({"extract"})
    with session_factory() as session:
        audit = Repositories.for_session(session).audit_log.list_recent(1)[0]
        assert audit.actor == OWNER
        assert audit.action == "pipeline.paused"
        assert audit.entity_type == "pipeline_control"
        assert audit.entity_id == "extract"
        assert audit.old_value == {"extract": False}
        assert audit.new_value == {"extract": True}
        assert audit.created_at == NOW

    # Repeating the same value is a no-op and does not add another audit row.
    same = set_control_paused(session_factory, "extract", True, actor=OWNER, now=NOW)
    assert not same.changed
    with session_factory() as session:
        audits = [
            row
            for row in Repositories.for_session(session).audit_log.list_recent()
            if row.entity_type == "pipeline_control"
        ]
        assert len(audits) == 1

    item = seed_item(
        session_factory,
        url="https://example.test/pause-extract",
        fetched_at=NOW,
    )
    assert (
        run_stage_once(
            session_factory,
            ExtractStage(),
            now=NOW,
            runtime_config=load_runtime_config(session_factory, base),
        )
        is None
    )
    with session_factory() as session:
        assert Repositories.for_session(session).items.get(item.id).status is ItemStatus.NEW

    resumed = set_control_paused(
        session_factory, "extract", False, actor=OWNER, now=NOW + timedelta(seconds=1)
    )
    assert resumed.changed and not resumed.paused
    outcome = run_stage_once(
        session_factory,
        ExtractStage(),
        now=NOW + timedelta(seconds=2),
        runtime_config=load_runtime_config(session_factory, base),
    )
    assert outcome is not None and outcome.status is ItemStatus.EXTRACTED

    # Global pause stops the bot's submit/notify/send cycle.
    ready_id = _seed_ready_direct(session_factory, url="https://example.test/pause-bot")
    publisher = FakePublisher()
    notifier = FakeDraftNotifier()
    toggle = toggle_control_paused(
        session_factory, "global", actor=OWNER, now=NOW + timedelta(seconds=3)
    )
    assert toggle.paused
    with session_factory() as session:
        audit = Repositories.for_session(session).audit_log.list_recent(1)[0]
        assert audit.action == "pipeline.paused" and audit.entity_id == "global"

    paused_cycle = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW + timedelta(seconds=4),
    )
    assert paused_cycle.submitted == ()
    assert paused_cycle.notifications == ()
    assert paused_cycle.sends == ()
    assert notifier.sent == []
    assert publisher.sent == []
    with session_factory() as session:
        assert Repositories.for_session(session).items.get(ready_id).status is ItemStatus.READY

    # Per-stage notify pause: submit still moves the item, but no draft is sent.
    set_control_paused(
        session_factory, "global", False, actor=OWNER, now=NOW + timedelta(seconds=5)
    )
    set_control_paused(session_factory, "notify", True, actor=OWNER, now=NOW + timedelta(seconds=5))
    notify_paused_cycle = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW + timedelta(seconds=6),
    )
    assert [outcome.status for outcome in notify_paused_cycle.submitted] == [
        ItemStatus.PENDING_APPROVAL
    ]
    assert notify_paused_cycle.notifications == ()
    assert notifier.sent == []

    set_control_paused(
        session_factory, "notify", False, actor=OWNER, now=NOW + timedelta(seconds=7)
    )
    notified = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW + timedelta(seconds=8),
    )
    assert [outcome.approver_id for outcome in notified.notifications] == ["101"]
    assert len(notifier.sent) == 1
    approved = approve_draft(
        session_factory,
        ready_id,
        actor=OWNER,
        user_id=101,
        base_settings=base,
        now=NOW + timedelta(seconds=9),
    )
    assert approved.ok and approved.status is ItemStatus.APPROVED

    set_control_paused(session_factory, "send", True, actor=OWNER, now=NOW + timedelta(seconds=10))
    send_paused = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW + timedelta(seconds=11),
    )
    assert send_paused.sends == ()
    assert publisher.sent == []

    set_control_paused(session_factory, "send", False, actor=OWNER, now=NOW + timedelta(seconds=12))
    sent = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW + timedelta(seconds=13),
    )
    assert [outcome.status for outcome in sent.sends] == [ItemStatus.PUBLISHED]
    assert len(publisher.sent) == 1
    with session_factory() as session:
        actions = [row.action for row in Repositories.for_session(session).audit_log.list_recent()]
        assert actions.count("pipeline.paused") >= 4
        assert actions.count("pipeline.resumed") >= 4

    # Fetcher respects fetch pause and resumes immediately without restart.
    calls: list[datetime] = []

    def fake_collect(
        session_factory: object,
        due_configs: list[SourceConfig],
        adapter_factory: object,
        *,
        now: object = None,
        max_age_hours: float = 12.0,
        config_version_id: int | None = None,
        logger: logging.Logger | None = None,
    ) -> list[object]:
        calls.append(now)  # type: ignore[arg-type]
        return []

    monkeypatch.setattr(fetcher, "collect_sources", fake_collect)
    set_control_paused(session_factory, "fetch", True, actor=OWNER, now=NOW + timedelta(seconds=20))
    fetcher.run_fetcher_loop(
        session_factory,
        [],
        lambda config: None,  # type: ignore[arg-type,return-value]
        poll_seconds=60,
        clock=lambda: NOW + timedelta(seconds=20),
        sleep=lambda seconds: None,
        logger=logging.getLogger("test.m3.fetcher"),
        max_cycles=1,
        config_loader=lambda: load_runtime_config(session_factory, base),
    )
    assert calls == []
    set_control_paused(
        session_factory, "fetch", False, actor=OWNER, now=NOW + timedelta(seconds=21)
    )
    fetcher.run_fetcher_loop(
        session_factory,
        [],
        lambda config: None,  # type: ignore[arg-type,return-value]
        poll_seconds=60,
        clock=lambda: NOW + timedelta(seconds=21),
        sleep=lambda seconds: None,
        logger=logging.getLogger("test.m3.fetcher"),
        max_cycles=1,
        config_loader=lambda: load_runtime_config(session_factory, base),
    )
    assert calls == [NOW + timedelta(seconds=21)]


def test_failed_items_can_be_viewed_retried_or_dropped_with_audit(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)

    # Failed at extract: no body text -> retry restarts from new.
    extract_item = seed_item(
        session_factory,
        url="https://example.test/fail-extract",
        body=None,
        fetched_at=NOW,
    )
    _fail_item(session_factory, extract_item.id, "extract boom")

    # Failed after extract: body present -> retry restarts from extracted.
    dedupe_item = seed_item(
        session_factory,
        url="https://example.test/fail-dedupe",
        status=ItemStatus.EXTRACTED,
        fetched_at=NOW,
    )
    _fail_item(session_factory, dedupe_item.id, "dedupe boom")

    # Failed at write: importance/category set -> retry restarts from selected.
    write_item = seed_item(
        session_factory,
        url="https://example.test/fail-write",
        status=ItemStatus.SELECTED,
        importance=4,
        category="politics",
        fetched_at=NOW,
    )
    _fail_item(session_factory, write_item.id, "write boom")
    detail = collect_item_detail(session_factory, base, write_item.id)
    assert detail is not None
    assert detail.status is ItemStatus.FAILED
    assert "write boom" in (detail.last_error or "")
    screen = render_item_screen(detail)
    assert "write boom" in screen.text
    assert "item.failed" in screen.text
    callbacks = [button.callback_data for row in screen.rows for button in row]
    assert item_action_callback("retry", write_item.id) in callbacks
    assert item_action_callback("drop", write_item.id) in callbacks
    assert view_callback("failed") in callbacks

    for item_id, target in (
        (extract_item.id, ItemStatus.NEW),
        (dedupe_item.id, ItemStatus.EXTRACTED),
        (write_item.id, ItemStatus.SELECTED),
    ):
        result = retry_failed_item(session_factory, item_id, actor=OWNER, now=NOW)
        assert result.ok and result.status is target
        detail = collect_item_detail(session_factory, base, item_id)
        assert detail is not None and detail.status is target
        assert detail.attempts == 0 and detail.last_error is None
        assert detail.history[0].action == "item.retried"
        assert detail.history[0].actor == OWNER
        assert detail.history[0].from_status == "failed"
        assert detail.history[0].to_status == target.value
        with pytest.raises(OperationError, match="not failed"):
            retry_failed_item(session_factory, item_id, actor=OWNER, now=NOW)
    with session_factory() as session:
        audit = Repositories.for_session(session).audit_log.list_recent(3)
        assert [row.action for row in audit] == ["item.retried"] * 3
        assert audit[0].actor == OWNER
        assert audit[0].old_value == {
            "status": "failed",
            "last_error": "write boom",
        }
        assert audit[0].new_value == {"status": "selected"}

    # Failed with a summary output -> retry restarts from ready.
    output_item = seed_item(
        session_factory,
        url="https://example.test/fail-submit",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        repos.outputs.create(
            item_id=output_item.id,
            title_text="عنوان",
            body_text="خلاصه",
            model="fake-model",
            prompt_version="writing-v1",
            created_at=NOW,
        )
    _fail_item(session_factory, output_item.id, "submit boom")
    output_retry = retry_failed_item(session_factory, output_item.id, actor=OWNER, now=NOW)
    assert output_retry.status is ItemStatus.READY

    # A failed item that already has a sent publication can never be retried.
    sent_item = seed_item(
        session_factory,
        url="https://example.test/fail-sent",
        status=ItemStatus.PUBLISHED,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        output = repos.outputs.create(
            item_id=sent_item.id,
            title_text="عنوان",
            body_text="خلاصه",
            model="fake-model",
            prompt_version="writing-v1",
            created_at=NOW,
        )
        publication = repos.publications.create_placeholder(
            output_id=output.id, channel="chan-a", approved_by="101"
        )
        repos.publications.mark_sent(publication, message_id="m-1", sent_at=NOW)
    _fail_item(session_factory, sent_item.id, "inconsistent failure")
    with pytest.raises(OperationError, match="sent publication"):
        retry_failed_item(session_factory, sent_item.id, actor=OWNER, now=NOW)

    # Drop requires a single-use confirmation owned by the same owner.
    drop_item = seed_item(
        session_factory,
        url="https://example.test/fail-drop",
        fetched_at=NOW,
    )
    _fail_item(session_factory, drop_item.id, "drop me")
    confirmation = prepare_item_confirmation(
        session_factory,
        drop_item.id,
        CONFIRM_DROP,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    confirm_screen = render_confirm_screen(
        collect_item_detail(session_factory, base, drop_item.id),  # type: ignore[arg-type]
        CONFIRM_DROP,
        confirmation.token,
    )
    assert "dropped" in confirm_screen.text
    with pytest.raises(OperationError, match="another user"):
        consume_confirmation(
            session_factory,
            confirmation.token,
            actor="owner:999",
            action=CONFIRM_DROP,
            entity_id=drop_item.id,
            now=NOW + timedelta(seconds=1),
        )
    with pytest.raises(OperationError, match="does not match"):
        consume_confirmation(
            session_factory,
            confirmation.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=drop_item.id,
            now=NOW + timedelta(seconds=2),
        )
    consumed = consume_confirmation(
        session_factory,
        confirmation.token,
        actor=OWNER,
        action=CONFIRM_DROP,
        entity_id=drop_item.id,
        now=NOW + timedelta(seconds=3),
    )
    assert consumed.used_at == NOW + timedelta(seconds=3)
    drop_result = drop_failed_item(
        session_factory, drop_item.id, actor=OWNER, reason="noise", now=NOW + timedelta(seconds=4)
    )
    assert drop_result.ok and drop_result.status is ItemStatus.REJECTED
    with session_factory() as session:
        repos = Repositories.for_session(session)
        dropped = repos.items.get(drop_item.id)
        assert dropped is not None and dropped.status is ItemStatus.REJECTED
        assert dropped.last_error is None
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.action == "item.dropped"
        assert audit.actor == OWNER
        assert audit.old_value["status"] == "failed"
        assert audit.new_value == {"status": "rejected"}
    drop_detail = collect_item_detail(session_factory, base, drop_item.id)
    assert drop_detail is not None and drop_detail.history[0].action == "item.dropped"
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            confirmation.token,
            actor=OWNER,
            action=CONFIRM_DROP,
            entity_id=drop_item.id,
            now=NOW + timedelta(seconds=5),
        )
    with pytest.raises(OperationError, match="not failed"):
        drop_failed_item(session_factory, drop_item.id, actor=OWNER, now=NOW)


def test_item_history_records_lifecycle_and_renders_paginated(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    item = seed_item(
        session_factory,
        url="https://example.test/m3-history",
        title="خبر تاریخچه",
        body="متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
        fetched_at=NOW,
    )
    run_automatic_stages(
        session_factory,
        ai=FakeAIProvider(),
        stages=(ExtractStage(), DedupeStage(), SelectStage(), WriteStage()),
        now=NOW,
    )
    detail = collect_item_detail(
        session_factory, base, item.id, history_page=0, history_page_size=2
    )
    assert detail is not None
    assert detail.history_total >= 5
    assert detail.history_total_pages >= 3
    assert len(detail.history) == 2
    all_detail = collect_item_detail(
        session_factory, base, item.id, history_page=99, history_page_size=50
    )
    assert all_detail is not None
    actions = [entry.action for entry in all_detail.history]
    assert {
        "item.created",
        "extract.completed",
        "dedupe.completed",
        "select.selected",
        "write.completed",
    } <= set(actions)
    for entry in all_detail.history:
        assert entry.actor in {"system", "processor"}
        assert entry.from_status != entry.to_status or entry.action == "item.created"
    screen = render_item_screen(detail)
    assert f"#{item.id}" in screen.text
    assert "page 1/" in screen.text
    assert "History" in screen.text
    callbacks = [button.callback_data for row in screen.rows for button in row]
    assert item_callback(item.id, 1) in callbacks
    assert view_callback("queue") in callbacks
    first_page = collect_item_detail(
        session_factory, base, item.id, history_page=0, history_page_size=2
    )
    second_page = collect_item_detail(
        session_factory, base, item.id, history_page=1, history_page_size=2
    )
    assert first_page is not None and second_page is not None
    assert [entry.id for entry in first_page.history] != [entry.id for entry in second_page.history]


def test_manager_approve_and_reject_drafts_are_idempotent_and_audited(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    seed_config(session_factory, base)
    approve_id = _seed_ready_item(session_factory, url="https://example.test/m3-approve")
    reject_id = _seed_ready_item(
        session_factory,
        url="https://example.test/m3-reject",
        title="خبر دوم برای بررسی",
        body="متن متفاوت خبر دوم درباره اقتصاد پاکستان و روابط تجاری منطقه.",
    )
    notifier = FakeDraftNotifier()
    cycle = run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW,
    )
    assert {outcome.item_id for outcome in cycle.submitted} == {approve_id, reject_id}
    assert len(notifier.sent) == 2

    approved = approve_draft(
        session_factory,
        approve_id,
        actor=OWNER,
        user_id=101,
        base_settings=base,
        now=NOW,
    )
    assert approved.ok and approved.status is ItemStatus.APPROVED
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.items.get(approve_id).status is ItemStatus.APPROVED
        outputs = session.scalars(select(Publication)).all()
        assert len(outputs) == 1
        assert outputs[0].approved_by == "101" and outputs[0].channel == "chan-a"
        audits = [row for row in repos.audit_log.list_recent() if row.action == "item.approved"]
        assert len(audits) == 1
        assert audits[0].actor == OWNER
        assert audits[0].old_value == {"status": "pending_approval"}
        assert audits[0].new_value == {"status": "approved"}
    # Double approve is idempotent: no second publication and no second audit.
    again = approve_draft(
        session_factory,
        approve_id,
        actor=OWNER,
        user_id=202,
        base_settings=base,
        now=NOW + timedelta(seconds=1),
    )
    assert again.ok and again.status is ItemStatus.APPROVED
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert session.scalar(select(func.count()).select_from(Publication)) == 1
        audits = [row for row in repos.audit_log.list_recent() if row.action == "item.approved"]
        assert len(audits) == 1
    detail = collect_item_detail(session_factory, base, approve_id)
    assert detail is not None
    assert detail.history[0].action == "approval.approved"
    assert detail.history[0].actor == OWNER

    rejected = reject_draft(
        session_factory,
        reject_id,
        actor=OWNER,
        user_id=101,
        reason="not suitable",
        now=NOW,
    )
    assert rejected.ok and rejected.status is ItemStatus.REJECTED
    after_reject = approve_draft(
        session_factory,
        reject_id,
        actor=OWNER,
        user_id=101,
        base_settings=base,
        now=NOW + timedelta(seconds=1),
    )
    assert not after_reject.ok
    again_reject = reject_draft(
        session_factory,
        reject_id,
        actor=OWNER,
        user_id=101,
        now=NOW + timedelta(seconds=2),
    )
    assert again_reject.ok and again_reject.status is ItemStatus.REJECTED
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.items.get(reject_id).status is ItemStatus.REJECTED
        reject_audits = [
            row for row in repos.audit_log.list_recent() if row.action == "item.rejected"
        ]
        assert len(reject_audits) == 1
        assert reject_audits[0].actor == OWNER
        assert reject_audits[0].details == {
            "rejected_by": "101",
            "reason": "not suitable",
        }
    # Missing channel in the active DB config is refused instead of guessing.
    set_setting(
        session_factory,
        "TELEGRAM_CHANNEL_ID",
        None,
        actor=OWNER,
        base_settings=base,
    )
    with pytest.raises(OperationError, match="TELEGRAM_CHANNEL_ID"):
        approve_draft(
            session_factory,
            approve_id,
            actor=OWNER,
            user_id=101,
            base_settings=base,
            now=NOW,
        )


def test_sending_items_can_be_marked_sent_or_resent_safely(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    seed_config(session_factory, base)

    # Mark sent: no external call, single-use confirm, never retried after publish.
    mark_id = _seed_sending_item(session_factory, url="https://example.test/m3-mark")
    detail = collect_item_detail(session_factory, base, mark_id)
    assert detail is not None and detail.status is ItemStatus.SENDING
    assert len(detail.publications) == 1 and detail.publications[0].sent_at is None
    item_screen = render_item_screen(detail)
    assert "Warning" in item_screen.text
    callbacks = [button.callback_data for row in item_screen.rows for button in row]
    assert item_action_callback("mark_sent", mark_id) in callbacks
    assert item_action_callback("resend", mark_id) in callbacks
    mark_confirmation = prepare_item_confirmation(
        session_factory,
        mark_id,
        CONFIRM_MARK_SENT,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    replacement = prepare_item_confirmation(
        session_factory,
        mark_id,
        CONFIRM_MARK_SENT,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            mark_confirmation.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=mark_id,
            now=NOW,
        )
    consume_confirmation(
        session_factory,
        replacement.token,
        actor=OWNER,
        action=CONFIRM_MARK_SENT,
        entity_id=mark_id,
        now=NOW,
    )
    marked = mark_sending_sent(
        session_factory, mark_id, actor=OWNER, now=NOW + timedelta(seconds=1)
    )
    assert marked.ok and marked.status is ItemStatus.PUBLISHED
    with session_factory() as session:
        repos = Repositories.for_session(session)
        publication = session.scalars(select(Publication)).one()
        assert publication.sent_at == NOW + timedelta(seconds=1)
        assert publication.message_id is None
        assert repos.items.get(mark_id).status is ItemStatus.PUBLISHED
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.action == "item.marked_sent" and audit.actor == OWNER
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            mark_confirmation.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=mark_id,
            now=NOW + timedelta(seconds=2),
        )
    with pytest.raises(OperationError, match="not sending"):
        prepare_item_confirmation(
            session_factory,
            mark_id,
            CONFIRM_MARK_SENT,
            actor=OWNER,
            base_settings=base,
            now=NOW + timedelta(seconds=3),
        )
    with pytest.raises(OperationError, match="not sending"):
        resend_sending_item(
            session_factory,
            mark_id,
            FakePublisher(),
            actor=OWNER,
            base_settings=base,
            now=NOW + timedelta(seconds=3),
        )

    # Resend success publishes once with the item template, channel and message id.
    resend_id = _seed_sending_item(session_factory, url="https://example.test/m3-resend")
    resend_confirm = prepare_item_confirmation(
        session_factory,
        resend_id,
        CONFIRM_RESEND,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    consume_confirmation(
        session_factory,
        resend_confirm.token,
        actor=OWNER,
        action=CONFIRM_RESEND,
        entity_id=resend_id,
        now=NOW,
    )
    publisher = FakePublisher()
    result = resend_sending_item(
        session_factory,
        resend_id,
        publisher,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(seconds=1),
    )
    assert result.ok and result.status is ItemStatus.PUBLISHED
    assert len(publisher.sent) == 1
    message = publisher.sent[0]
    assert message.channel == "chan-a"
    assert "ارسال گیرکرده" in message.text
    assert "Fake News" in message.text
    assert "https://example.test/m3-resend" in message.text
    with session_factory() as session:
        repos = Repositories.for_session(session)
        publication = session.scalars(
            select(Publication).order_by(Publication.id.desc()).limit(1)
        ).one()
        assert publication.message_id == "fake-1"
        assert publication.sent_at == NOW + timedelta(seconds=1)
        assert repos.items.get(resend_id).status is ItemStatus.PUBLISHED
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.action == "item.resent" and audit.actor == OWNER
    detail = collect_item_detail(session_factory, base, resend_id)
    assert detail is not None
    assert detail.history[0].action == "item.resent" and detail.history[0].actor == OWNER
    with pytest.raises(OperationError, match="not sending"):
        resend_sending_item(
            session_factory,
            resend_id,
            publisher,
            actor=OWNER,
            base_settings=base,
            now=NOW + timedelta(seconds=2),
        )
    assert len(publisher.sent) == 1

    # Resend failure keeps the item in sending; the used confirmation cannot retry.
    fail_id = _seed_sending_item(session_factory, url="https://example.test/m3-resend-fail")
    failing_confirm = prepare_item_confirmation(
        session_factory,
        fail_id,
        CONFIRM_RESEND,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    consume_confirmation(
        session_factory,
        failing_confirm.token,
        actor=OWNER,
        action=CONFIRM_RESEND,
        entity_id=fail_id,
        now=NOW,
    )
    failing_publisher = FakePublisher(fail_times=1)
    failed = resend_sending_item(
        session_factory,
        fail_id,
        failing_publisher,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(seconds=1),
    )
    assert not failed.ok and failed.status is ItemStatus.SENDING
    with session_factory() as session:
        repos = Repositories.for_session(session)
        row = repos.items.get(fail_id)
        assert row is not None and row.status is ItemStatus.SENDING
        assert row.last_error is not None and "fake publisher failure" in row.last_error
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.action == "item.resend_failed"
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            failing_confirm.token,
            actor=OWNER,
            action=CONFIRM_RESEND,
            entity_id=fail_id,
            now=NOW + timedelta(seconds=2),
        )
    retry_confirm = prepare_item_confirmation(
        session_factory,
        fail_id,
        CONFIRM_RESEND,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(seconds=3),
    )
    consume_confirmation(
        session_factory,
        retry_confirm.token,
        actor=OWNER,
        action=CONFIRM_RESEND,
        entity_id=fail_id,
        now=NOW + timedelta(seconds=3),
    )
    healthy = FakePublisher()
    recovered = resend_sending_item(
        session_factory,
        fail_id,
        healthy,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(seconds=4),
    )
    assert recovered.ok and recovered.status is ItemStatus.PUBLISHED
    assert len(healthy.sent) == 1

    # Two concurrent resend calls for the same item still publish exactly once:
    # the item row lock serializes them and the second sees published.
    concurrent_id = _seed_sending_item(session_factory, url="https://example.test/m3-concurrent")
    concurrent_confirm = prepare_item_confirmation(
        session_factory,
        concurrent_id,
        CONFIRM_RESEND,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    consume_confirmation(
        session_factory,
        concurrent_confirm.token,
        actor=OWNER,
        action=CONFIRM_RESEND,
        entity_id=concurrent_id,
        now=NOW,
    )

    class SlowPublisher(FakePublisher):
        def publish(self, message):
            time.sleep(0.25)
            return super().publish(message)

    slow = SlowPublisher()

    def attempt() -> tuple[str, object]:
        try:
            outcome = resend_sending_item(
                session_factory,
                concurrent_id,
                slow,
                actor=OWNER,
                base_settings=base,
                now=NOW + timedelta(seconds=5),
            )
            return "ok", outcome
        except OperationError as exc:
            return "error", str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(kind for kind, _ in results) == ["error", "ok"]
    assert len(slow.sent) == 1
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.items.get(concurrent_id).status is ItemStatus.PUBLISHED
        publications = [
            row
            for row in session.scalars(select(Publication).order_by(Publication.id))
            if row.sent_at is not None
        ]
        # Exactly one publication per item was marked sent.
        assert sum(1 for row in publications if row.sent_at == NOW + timedelta(seconds=5)) == 1


def test_confirmation_expires_and_only_newest_token_stays_valid(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    item_id = _seed_sending_item(session_factory, url="https://example.test/m3-confirm-expiry")
    older = prepare_item_confirmation(
        session_factory,
        item_id,
        CONFIRM_MARK_SENT,
        actor=OWNER,
        base_settings=base,
        now=NOW,
    )
    newer = prepare_item_confirmation(
        session_factory,
        item_id,
        CONFIRM_MARK_SENT,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(seconds=1),
    )
    assert older.token != newer.token
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            older.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=item_id,
            now=NOW + timedelta(seconds=2),
        )
    with pytest.raises(OperationError, match="expired"):
        consume_confirmation(
            session_factory,
            newer.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=item_id,
            now=NOW + timedelta(minutes=15, seconds=2),
        )
    with session_factory() as session:
        assert Repositories.for_session(session).items.get(item_id).status is ItemStatus.SENDING

    cancelled = prepare_item_confirmation(
        session_factory,
        item_id,
        CONFIRM_MARK_SENT,
        actor=OWNER,
        base_settings=base,
        now=NOW + timedelta(minutes=1),
    )
    cancelled_record = cancel_confirmation(
        session_factory,
        cancelled.token,
        actor=OWNER,
        now=NOW + timedelta(minutes=1),
    )
    assert cancelled_record.used_at == NOW + timedelta(minutes=1)
    with pytest.raises(OperationError, match="already used"):
        consume_confirmation(
            session_factory,
            cancelled.token,
            actor=OWNER,
            action=CONFIRM_MARK_SENT,
            entity_id=item_id,
            now=NOW + timedelta(minutes=2),
        )


def _callback_obj(
    data: str,
    *,
    user_id: int = 101,
    chat_id: int = 101,
    chat_type: str = "private",
) -> tuple[SimpleNamespace, list[str | None], list[tuple[str, object]]]:
    answers: list[str | None] = []
    edits: list[tuple[str, object]] = []

    async def answer(text: str | None = None, **kwargs: object) -> None:
        answers.append(text)

    async def edit_text(text: str, reply_markup: object = None) -> None:
        edits.append((text, reply_markup))

    callback = SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=chat_id, type=chat_type),
            edit_text=edit_text,
        ),
        answer=answer,
    )
    return callback, answers, edits


def test_manager_callback_operations_flow_and_access_control(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_source(session_factory)
    seed_config(session_factory, base)
    item_id = _seed_ready_item(session_factory, url="https://example.test/m3-handler")
    run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=FakeDraftNotifier(),
        mode=PublishingMode.APPROVAL,
        channel="chan-a",
        approver_ids=(101,),
        now=NOW,
    )
    publisher = FakePublisher()
    handler = make_callback_handler(
        session_factory,
        base,
        [101],
        clock=lambda: NOW,
        logger=logging.getLogger("test.m3.handler"),
        publisher=publisher,
    )

    # Unlisted user cannot approve, even with valid callback data.
    denied, denied_answers, denied_edits = _callback_obj(
        item_action_callback("approve", item_id), user_id=999, chat_id=999
    )
    asyncio.run(handler(denied))  # type: ignore[arg-type]
    assert denied_answers == [] and denied_edits == []
    with session_factory() as session:
        assert Repositories.for_session(session).items.get(item_id).status is (
            ItemStatus.PENDING_APPROVAL
        )

    # Owner approve via callback updates the screen and records the decision.
    approve_cb, answers, edits = _callback_obj(item_action_callback("approve", item_id))
    asyncio.run(handler(approve_cb))  # type: ignore[arg-type]
    assert answers[-1] is not None and "Approved" in answers[-1]
    assert len(edits) == 1 and f"#{item_id}" in edits[0][0]
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.items.get(item_id).status is ItemStatus.APPROVED
        assert session.scalar(select(Publication).where(Publication.approved_by == "101"))

    # Pause toggle callback changes control state and shows controls screen.
    control_cb, answers, edits = _callback_obj("mgr:ctl:global")
    asyncio.run(handler(control_cb))  # type: ignore[arg-type]
    assert answers[-1] is not None and "paused" in answers[-1]
    assert "Controls" in edits[0][0]
    assert load_paused_controls(session_factory) == frozenset({"global"})
    control_cb, answers, edits = _callback_obj("mgr:ctl:global")
    asyncio.run(handler(control_cb))  # type: ignore[arg-type]
    assert answers[-1] is not None and "resumed" in answers[-1]
    assert load_paused_controls(session_factory) == frozenset()

    # Sending confirm flow: prepare then only owner confirm executes resend once.
    sending_id = _seed_sending_item(session_factory, url="https://example.test/m3-handler-send")
    resend_cb, answers, edits = _callback_obj(item_action_callback("resend", sending_id))
    asyncio.run(handler(resend_cb))  # type: ignore[arg-type]
    assert answers[-1] is not None and "Confirm" in answers[-1]
    assert len(edits) == 1 and "Confirm action" in edits[0][0]
    markup = edits[0][1]
    confirm_data = markup.inline_keyboard[0][0].callback_data  # type: ignore[attr-defined]
    assert confirm_data and confirm_data.startswith("mgr:confirm:")

    denied_confirm, denied_answers, denied_edits = _callback_obj(
        confirm_data, user_id=999, chat_id=999
    )
    asyncio.run(handler(denied_confirm))  # type: ignore[arg-type]
    assert denied_answers == [] and denied_edits == []
    assert publisher.sent == []
    with session_factory() as session:
        assert Repositories.for_session(session).items.get(sending_id).status is ItemStatus.SENDING

    confirm_cb, answers, edits = _callback_obj(confirm_data)
    asyncio.run(handler(confirm_cb))  # type: ignore[arg-type]
    assert answers[-1] is not None and "Resent" in answers[-1]
    assert len(edits) == 1 and f"#{sending_id}" in edits[0][0]
    assert len(publisher.sent) == 1
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.items.get(sending_id).status is ItemStatus.PUBLISHED
        assert (
            session.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "item.resent")
            )
            == 1
        )

    # Replaying the same confirm callback is rejected and never posts again.
    replay_cb, replay_answers, replay_edits = _callback_obj(confirm_data)
    asyncio.run(handler(replay_cb))  # type: ignore[arg-type]
    assert replay_answers[-1] is not None and "already used" in replay_answers[-1]
    assert replay_edits == []
    assert len(publisher.sent) == 1

    # Callback helpers used by screens remain valid routes.
    assert confirm_callback("abcd1234") == "mgr:confirm:abcd1234"
    assert view_callback("sending") == "mgr:view:sending:0"
