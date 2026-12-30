"""Phase M1: database-backed config foundation, seed, versioning and reload."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.ai.scoring import SCORING_PROMPT_PATH
from app.ai.writing import WRITING_PROMPT_PATH
from app.core.config_service import (
    activate_prompt_version,
    record_process_heartbeat,
    revert_config_version,
    seed_config,
    set_filters,
    set_prompt,
    set_setting,
    set_sources,
    set_template,
    start_process_heartbeat,
)
from app.core.filters import (
    DedupeSettings,
    FiltersConfig,
    SelectionSettings,
    default_filters_config,
)
from app.core.runtime_config import (
    EDITABLE_SETTING_FIELDS,
    load_runtime_config,
    resolve_item_template,
)
from app.core.settings import Settings
from app.core.statuses import ItemStatus
from app.db.repositories import Repositories
from app.entrypoints import bot as bot_module
from app.entrypoints import fetcher, processor
from app.pipeline.collection import SourceCollectionOutcome
from app.pipeline.runner import run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.write import WriteStage
from app.publishing.fake import (
    FakeAdminNotifier,
    FakeDraftNotifier,
    FakePublisher,
)
from app.publishing.templates import DEFAULT_POST_TEMPLATE
from app.sources.config import SourceConfig
from tests.integration.helpers import NOW, seed_item, seed_source

ROOT = Path(__file__).resolve().parents[2]
TEST_DB_URL = "postgresql+psycopg://news:news@localhost:5432/pakistan_news"


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": TEST_DB_URL,
        "sources_config_path": ROOT / "config" / "sources.yaml",
        "filters_config_path": ROOT / "config" / "filters.yaml",
        "telegram_approver_ids": [101],
        "telegram_owner_ids": [101],
        "telegram_bot_token": "test-token",
        "telegram_channel_id": "chan-a",
        "telegram_admin_chat_ids": [101],
        "nvidia_scoring_model": "score-original",
        "nvidia_writing_model": "write-original",
        "collection_max_age_hours": 12,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _new_source(source_id: str = "mid-fa") -> SourceConfig:
    return SourceConfig(
        id=source_id,
        name="Mid News",
        type="rss",
        url=f"https://{source_id}.test/rss",
        language="fa",
        enabled=True,
        fetch_interval_seconds=60,
    )


def test_seed_is_idempotent_and_does_not_overwrite_db_changes(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings(telegram_approver_ids=[101, 202], telegram_owner_ids=[101])
    first = seed_config(session_factory, base)
    assert first is not None
    assert first.is_active
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.config_versions.count() == 1
        assert set(repos.settings.values()) == set(EDITABLE_SETTING_FIELDS)
        prompt_rows = repos.prompt_versions.list_for_key("scoring") + (
            repos.prompt_versions.list_for_key("writing")
        )
        assert len(prompt_rows) == 2
        assert all(row.is_active for row in prompt_rows)
        admins = {row.telegram_user_id: row.role for row in repos.admins.list_all()}
        assert admins == {101: "owner", 202: "approver"}
        assert [row.action for row in repos.audit_log.list_recent()] == ["config.seeded"]
    assert isinstance(first.config, dict)
    assert set(first.config) == {"settings", "sources", "filters", "prompts", "template"}

    # Second seed is a no-op.
    assert seed_config(session_factory, base) is None
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.config_versions.count() == 1
        assert len(repos.prompt_versions.list_for_key("scoring")) == 1
        assert len(repos.admins.list_all()) == 2
        assert len(repos.audit_log.list_recent()) == 1

    # A DB edit survives a later seed run with different file/env defaults.
    updated = set_setting(
        session_factory,
        "NVIDIA_WRITING_MODEL",
        "db-model",
        actor="owner:101",
        base_settings=base,
    )
    assert seed_config(session_factory, _settings(nvidia_writing_model="other")) is None
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.settings.get_value("NVIDIA_WRITING_MODEL") == "db-model"
        assert repos.config_versions.get_active().id == updated.id
        assert repos.config_versions.count() == 2


def test_seed_falls_back_to_approver_ids_for_owner(
    session_factory: sessionmaker[Session],
) -> None:
    seed_config(
        session_factory,
        _settings(telegram_owner_ids=[], telegram_approver_ids=[303]),
    )
    with session_factory() as session:
        admin = Repositories.for_session(session).admins.get(303)
        assert admin is not None
        assert admin.role == "owner"


def test_setting_change_is_validated_versioned_audited_and_reversible(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    initial = seed_config(session_factory, base)
    assert initial is not None
    new_version = set_setting(
        session_factory,
        "COLLECTION_MAX_AGE_HOURS",
        6,
        actor="owner:101",
        note="shorter window",
        base_settings=base,
    )
    assert new_version.id != initial.id
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == new_version.id
    assert runtime.settings.collection_max_age_hours == 6.0
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.settings.get_value("COLLECTION_MAX_AGE_HOURS") == 6.0
        old = repos.config_versions.get(initial.id)
        assert old is not None and not old.is_active
        assert old.config["settings"]["COLLECTION_MAX_AGE_HOURS"] == 12
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.actor == "owner:101"
        assert audit.action == "setting.updated"
        assert audit.entity_id == "COLLECTION_MAX_AGE_HOURS"
        assert audit.old_value == {"COLLECTION_MAX_AGE_HOURS": 12}
        assert audit.new_value == {"COLLECTION_MAX_AGE_HOURS": 6.0}
        assert audit.details == {"config_version_id": new_version.id}

    # Invalid or non-editable values are rejected without new versions.
    with pytest.raises(ValueError):
        set_setting(
            session_factory,
            "COLLECTION_MAX_AGE_HOURS",
            0,
            actor="owner:101",
            base_settings=base,
        )
    with pytest.raises(ValueError, match="not editable"):
        set_setting(
            session_factory,
            "NVIDIA_API_KEY",
            "secret",
            actor="owner:101",
            base_settings=base,
        )
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.config_versions.count() == 2
        assert repos.config_versions.get_active().id == new_version.id
        assert repos.settings.get_value("COLLECTION_MAX_AGE_HOURS") == 6.0

    reverted = revert_config_version(
        session_factory, initial.id, actor="owner:101", base_settings=base
    )
    assert reverted.id not in {initial.id, new_version.id}
    assert reverted.reverted_from_id == initial.id
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == reverted.id
    assert runtime.settings.collection_max_age_hours == 12.0
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.config_versions.count() == 3
        assert repos.settings.get_value("COLLECTION_MAX_AGE_HOURS") == 12
        actions = [row.action for row in repos.audit_log.list_recent()]
        assert "config.reverted" in actions
    with pytest.raises(LookupError):
        revert_config_version(session_factory, 999999, actor="owner:101", base_settings=base)


def test_sources_filters_and_template_updates_are_versioned_and_reversible(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    initial = seed_config(session_factory, base)
    assert initial is not None
    source_version = set_sources(
        session_factory, [_new_source()], actor="owner:101", base_settings=base
    )
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == source_version.id
    assert [source.id for source in runtime.sources] == ["mid-fa"]

    with pytest.raises(ValueError):
        set_sources(
            session_factory,
            [
                {
                    "id": "bad-url",
                    "name": "Bad",
                    "url": "ftp://bad.test/rss",
                    "language": "fa",
                },
            ],
            actor="owner:101",
            base_settings=base,
        )
    with pytest.raises(ValueError):
        set_sources(
            session_factory,
            [_new_source("dup-fa"), _new_source("dup-fa")],
            actor="owner:101",
            base_settings=base,
        )

    filters = FiltersConfig(
        keywords=("pakistan",),
        dedupe=DedupeSettings(embedding_max_chars=1234),
        selection=SelectionSettings(min_relevance=4, min_importance=3),
    )
    filters_version = set_filters(session_factory, filters, actor="owner:101", base_settings=base)
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == filters_version.id
    assert runtime.filters.keywords == ("pakistan",)
    assert runtime.filters.dedupe.embedding_max_chars == 1234
    assert runtime.filters.selection.min_relevance == 4
    with pytest.raises(ValueError):
        set_filters(session_factory, {"keywords": []}, actor="owner:101", base_settings=base)

    template_version = set_template(
        session_factory,
        {"source_label": "SRC"},
        actor="owner:101",
        base_settings=base,
    )
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == template_version.id
    assert runtime.template["source_label"] == "SRC"
    assert runtime.template["date_label"] == DEFAULT_POST_TEMPLATE["date_label"]
    with pytest.raises(ValueError):
        set_template(
            session_factory,
            {"source_label": "  "},
            actor="owner:101",
            base_settings=base,
        )
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert repos.config_versions.count() == 4
        actions = {row.action for row in repos.audit_log.list_recent()}
        assert {"sources.updated", "filters.updated", "template.updated"} <= actions
        original = repos.config_versions.get(initial.id)
        assert original is not None and len(original.config["sources"]) > 1

    reverted = revert_config_version(
        session_factory, source_version.id, actor="owner:101", base_settings=base
    )
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id == reverted.id
    assert [source.id for source in runtime.sources] == ["mid-fa"]
    assert runtime.filters.keywords == default_filters_config().keywords
    assert runtime.template == DEFAULT_POST_TEMPLATE


def test_prompt_versions_activate_and_snapshot_reversibly(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    seed_config(session_factory, base)
    original_content = WRITING_PROMPT_PATH.read_text(encoding="utf-8")
    new_row = set_prompt(
        session_factory,
        "writing",
        "NEW WRITING PROMPT",
        actor="owner:101",
        note="candidate",
        base_settings=base,
    )
    assert new_row.version == "writing-v2"
    assert new_row.is_active
    runtime = load_runtime_config(session_factory, base)
    assert runtime.prompt("writing").content == "NEW WRITING PROMPT"
    assert runtime.prompt("writing").version == "writing-v2"
    prompt_config_version = runtime.version_id
    with session_factory() as session:
        repos = Repositories.for_session(session)
        rows = repos.prompt_versions.list_for_key("writing")
        assert [(row.version, row.is_active) for row in rows] == [
            ("writing-v1", False),
            ("writing-v2", True),
        ]
        audit = repos.audit_log.list_recent(1)[0]
        assert audit.action == "prompt.created"
        assert audit.new_value == {"prompt_key": "writing", "version": "writing-v2"}

    with pytest.raises(ValueError):
        set_prompt(
            session_factory,
            "writing",
            "another",
            version="writing-v2",
            actor="owner:101",
            base_settings=base,
        )
    with pytest.raises(ValueError):
        set_prompt(session_factory, "writing", "   ", actor="owner:101", base_settings=base)
    with pytest.raises(ValueError):
        set_prompt(session_factory, "unknown", "text", actor="owner:101", base_settings=base)
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert len(repos.prompt_versions.list_for_key("writing")) == 2

    activated = activate_prompt_version(
        session_factory, "writing", "writing-v1", actor="owner:101", base_settings=base
    )
    assert activated.version == "writing-v1"
    assert activated.is_active
    runtime = load_runtime_config(session_factory, base)
    assert runtime.prompt("writing").content == original_content
    assert runtime.prompt("writing").version == "writing-v1"

    reverted = revert_config_version(
        session_factory, prompt_config_version, actor="owner:101", base_settings=base
    )
    assert reverted.reverted_from_id == prompt_config_version
    runtime = load_runtime_config(session_factory, base)
    assert runtime.prompt("writing").version == "writing-v2"
    assert runtime.prompt("writing").content == "NEW WRITING PROMPT"
    with session_factory() as session:
        repos = Repositories.for_session(session)
        active = repos.prompt_versions.get_active("writing")
        assert active is not None and active.version == "writing-v2"


def test_unseeded_runtime_config_falls_back_to_env_and_files(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings()
    runtime = load_runtime_config(session_factory, base)
    assert runtime.version_id is None
    assert runtime.settings.nvidia_writing_model == "write-original"
    assert {source.id for source in runtime.sources} >= {"dawn-en", "irna-fa"}
    assert runtime.filters.keywords
    assert runtime.prompt("scoring").version == "scoring-v1"
    assert runtime.prompt("writing").version == "writing-v1"
    assert runtime.template == DEFAULT_POST_TEMPLATE


def test_pinned_item_uses_its_fetch_time_config_after_active_changes(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings(
        nvidia_scoring_model="score-original",
        nvidia_writing_model="write-original",
    )
    seed_source(session_factory)
    initial = seed_config(session_factory, base)
    assert initial is not None
    set_setting(
        session_factory,
        "NVIDIA_SCORING_MODEL",
        "score-new",
        actor="owner:101",
        base_settings=base,
    )
    set_setting(
        session_factory,
        "NVIDIA_WRITING_MODEL",
        "write-new",
        actor="owner:101",
        base_settings=base,
    )
    set_prompt(
        session_factory,
        "scoring",
        "NEW SCORING PROMPT",
        actor="owner:101",
        base_settings=base,
    )
    set_prompt(
        session_factory,
        "writing",
        "NEW WRITING PROMPT",
        actor="owner:101",
        base_settings=base,
    )
    set_template(
        session_factory,
        {"source_label": "NEW SRC"},
        actor="owner:101",
        base_settings=base,
    )
    active_runtime = load_runtime_config(session_factory, base)
    pinned_item = seed_item(
        session_factory,
        url="https://example.test/pinned",
        title="Pakistan pinned item",
        body="Pakistan pinned body",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
        config_version_id=initial.id,
    )
    unpinned_item = seed_item(
        session_factory,
        url="https://example.test/unpinned",
        title="Pakistan unpinned item",
        body="Pakistan unpinned body",
        status=ItemStatus.DEDUPED,
        fetched_at=NOW,
    )
    original_scoring_prompt = SCORING_PROMPT_PATH.read_text(encoding="utf-8")
    original_writing_prompt = WRITING_PROMPT_PATH.read_text(encoding="utf-8")
    ai = FakeAIProvider()

    expected_select = {
        pinned_item.id: ("score-original", "scoring-v1", original_scoring_prompt),
        unpinned_item.id: ("score-new", "scoring-v2", "NEW SCORING PROMPT"),
    }
    for _ in range(2):
        outcome = run_stage_once(
            session_factory,
            SelectStage(),
            ai=ai,
            now=NOW,
            runtime_config=active_runtime,
        )
        assert outcome is not None
        article = ai.score_calls[-1]
        assert (
            article.model,
            article.prompt_version,
            article.prompt,
        ) == expected_select[outcome.item_id]

    expected_write = {
        pinned_item.id: ("write-original", "writing-v1", original_writing_prompt),
        unpinned_item.id: ("write-new", "writing-v2", "NEW WRITING PROMPT"),
    }
    active_runtime = load_runtime_config(session_factory, base)
    for _ in range(2):
        outcome = run_stage_once(
            session_factory,
            WriteStage(),
            ai=ai,
            now=NOW,
            runtime_config=active_runtime,
        )
        assert outcome is not None
        article = ai.calls[-1]
        assert (
            article.model,
            article.prompt_version,
            article.prompt,
        ) == expected_write[outcome.item_id]

    with session_factory() as session:
        repos = Repositories.for_session(session)
        pinned_reloaded = repos.items.get(pinned_item.id)
        unpinned_reloaded = repos.items.get(unpinned_item.id)
        assert pinned_reloaded is not None and unpinned_reloaded is not None
        assert (
            resolve_item_template(repos, pinned_reloaded, active_config=active_runtime)
            == DEFAULT_POST_TEMPLATE
        )
        assert (
            resolve_item_template(repos, unpinned_reloaded, active_config=active_runtime)[
                "source_label"
            ]
            == "NEW SRC"
        )


def test_fetcher_loop_reloads_sources_and_max_age_without_restart(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _settings(collection_max_age_hours=12)
    seed_config(session_factory, base)
    calls: list[tuple[tuple[str, ...], float, int | None]] = []

    def fake_collect(
        session_factory: object,
        due_configs: list[SourceConfig],
        adapter_factory: object,
        *,
        now: datetime | None = None,
        max_age_hours: float = 12.0,
        config_version_id: int | None = None,
        logger: logging.Logger | None = None,
    ) -> list[SourceCollectionOutcome]:
        calls.append((tuple(config.id for config in due_configs), max_age_hours, config_version_id))
        return [
            SourceCollectionOutcome(source_id=config.id, fetched=1, inserted=1)
            for config in due_configs
        ]

    monkeypatch.setattr(fetcher, "collect_sources", fake_collect)
    updated: list[bool] = []

    def sleep(seconds: float) -> None:
        if not updated:
            set_setting(
                session_factory,
                "COLLECTION_MAX_AGE_HOURS",
                3,
                actor="owner:101",
                base_settings=base,
            )
            set_sources(session_factory, [_new_source()], actor="owner:101", base_settings=base)
            updated.append(True)

    fetcher.run_fetcher_loop(
        session_factory,
        [],
        lambda config: None,  # type: ignore[arg-type,return-value]
        poll_seconds=60,
        clock=lambda: NOW,
        sleep=sleep,
        logger=logging.getLogger("test.m1.fetcher"),
        max_cycles=2,
        config_loader=lambda: load_runtime_config(session_factory, base),
    )
    assert len(calls) == 2
    assert set(calls[0][0]) == {"dawn-en", "irna-fa"}
    assert calls[0][1] == 12.0
    assert calls[1] == (("mid-fa",), 3.0, load_runtime_config(session_factory, base).version_id)


def test_processor_loop_reloads_settings_without_restart(
    session_factory: sessionmaker[Session],
) -> None:
    base = _settings(nvidia_writing_model="write-original")
    seed_config(session_factory, base)
    seen: list[tuple[int | None, str]] = []
    updated: list[bool] = []

    def stage_factory(runtime):
        seen.append((runtime.version_id, runtime.settings.nvidia_writing_model))
        return ()

    def sleep(seconds: float) -> None:
        if not updated:
            set_setting(
                session_factory,
                "NVIDIA_WRITING_MODEL",
                "write-new",
                actor="owner:101",
                base_settings=base,
            )
            updated.append(True)

    processor.run_processor_loop(
        session_factory,
        (),
        poll_seconds=60,
        clock=lambda: NOW,
        sleep=sleep,
        logger=logging.getLogger("test.m1.processor"),
        max_cycles=2,
        config_loader=lambda: load_runtime_config(session_factory, base),
        stage_factory=stage_factory,
        provider_factory=lambda runtime: object(),  # type: ignore[return-value]
    )
    assert [model for _, model in seen] == ["write-original", "write-new"]
    assert seen[0][0] != seen[1][0]


class _TimedFakePublisher(FakePublisher):
    def set_timeout(self, timeout: float) -> None:
        self.timeout = timeout

    def close(self) -> None:
        self.closed = True


class _TimedFakeNotifier(FakeDraftNotifier):
    def set_timeout(self, timeout: float) -> None:
        self.timeout = timeout

    def close(self) -> None:
        self.closed = True


class _TimedFakeAdminNotifier(FakeAdminNotifier):
    def set_timeout(self, timeout: float) -> None:
        self.timeout = timeout

    def close(self) -> None:
        self.closed = True


def _seed_ready_item(session_factory: sessionmaker[Session], *, url: str, title: str) -> int:
    item = seed_item(
        session_factory,
        url=url,
        title=title,
        body="Pakistan body text",
        status=ItemStatus.READY,
        fetched_at=NOW,
    )
    with session_factory() as session, session.begin():
        Repositories.for_session(session).outputs.create(
            item_id=item.id,
            title_text=title,
            body_text="Summary text",
            model="fake-model",
            prompt_version="writing-v1",
            tokens_in=1,
            tokens_out=1,
            created_at=NOW,
        )
    return item.id


def test_bot_process_reloads_mode_channel_and_template_without_restart(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _settings(publishing_mode="approval", telegram_channel_id="chan-a")
    seed_source(session_factory)
    seed_config(session_factory, base)
    first_item_id = _seed_ready_item(
        session_factory, url="https://example.test/bot-1", title="First item"
    )
    publisher = _TimedFakePublisher()
    notifier = _TimedFakeNotifier()
    admin_notifier = _TimedFakeAdminNotifier()
    results: list[bot_module.BotCycleResult] = []
    done = asyncio.Event()

    class _FakeBotSession:
        async def close(self) -> None:
            return None

    class _FakeBot:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.session = _FakeBotSession()

    class _FakeDispatcher:
        async def start_polling(self, bot: object, **kwargs: object) -> None:
            await asyncio.wait_for(done.wait(), timeout=10)

    async def fake_run_bot_loop(cycle, *, poll_seconds, logger):
        try:
            await _run_fake_bot_cycles(cycle)
        finally:
            done.set()

    async def _run_fake_bot_cycles(cycle):
        results.append(await asyncio.to_thread(cycle))
        set_setting(
            session_factory,
            "PUBLISHING_MODE",
            "auto",
            actor="owner:101",
            base_settings=base,
        )
        set_setting(
            session_factory,
            "TELEGRAM_CHANNEL_ID",
            "chan-b",
            actor="owner:101",
            base_settings=base,
        )
        set_template(
            session_factory,
            {"source_label": "SRC", "date_label": "DATE", "link_label": "LINK"},
            actor="owner:101",
            base_settings=base,
        )
        _seed_ready_item(session_factory, url="https://example.test/bot-2", title="Second item")
        results.append(await asyncio.to_thread(cycle))

    monkeypatch.setattr(bot_module, "Bot", _FakeBot)
    monkeypatch.setattr(bot_module, "TelegramPublisher", lambda **kwargs: publisher)
    monkeypatch.setattr(bot_module, "TelegramDraftNotifier", lambda **kwargs: notifier)
    monkeypatch.setattr(bot_module, "TelegramAdminNotifier", lambda **kwargs: admin_notifier)
    monkeypatch.setattr(bot_module, "build_dispatcher", lambda handler: _FakeDispatcher())
    monkeypatch.setattr(bot_module, "run_bot_loop", fake_run_bot_loop)

    asyncio.run(bot_module.run_bot(base, session_factory, log=logging.getLogger("test.m1.bot")))
    assert len(results) == 2
    assert results[0].submitted[0].item_id == first_item_id
    assert len(notifier.sent) == 1
    assert DEFAULT_POST_TEMPLATE["source_label"] in notifier.sent[0].draft.text
    assert results[1].submitted[0].status == ItemStatus.APPROVED
    assert results[1].sends[0].item_id != first_item_id
    message = publisher.sent[0]
    assert message.channel == "chan-b"
    assert "SRC Fake News" in message.text
    assert "DATE " in message.text
    assert "LINK https://example.test/bot-2" in message.text
    assert notifier.sent[0].chat_id == "101"
    assert publisher.closed and notifier.closed and admin_notifier.closed
    with session_factory() as session:
        heartbeat = Repositories.for_session(session).process_heartbeats.get("bot")
        assert heartbeat is not None
        assert heartbeat.status == "running"


def test_heartbeat_start_and_record(session_factory: sessionmaker[Session]) -> None:
    start_process_heartbeat(session_factory, "processor", at=NOW)
    with session_factory() as session:
        row = Repositories.for_session(session).process_heartbeats.get("processor")
        assert row is not None
        assert row.started_at == NOW
        assert row.last_seen_at == NOW
        assert row.last_cycle_at is None
        assert row.status == "running"
    record_process_heartbeat(
        session_factory,
        "processor",
        at=NOW + timedelta(seconds=60),
        status="error",
        error="boom",
    )
    with session_factory() as session:
        row = Repositories.for_session(session).process_heartbeats.get("processor")
        assert row is not None
        assert row.last_seen_at == NOW + timedelta(seconds=60)
        assert row.last_cycle_at == NOW + timedelta(seconds=60)
        assert row.status == "error"
        assert row.last_error == "boom"
    record_process_heartbeat(
        session_factory,
        "processor",
        at=NOW + timedelta(seconds=120),
        status="running",
    )
    with session_factory() as session:
        row = Repositories.for_session(session).process_heartbeats.get("processor")
        assert row is not None
        assert row.status == "running"
        assert row.last_error is None
