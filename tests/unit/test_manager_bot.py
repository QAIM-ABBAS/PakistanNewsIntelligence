"""Unit tests for the Phase M2 manager bot access control and menu handlers."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.entrypoints import manager as manager_module
from app.entrypoints.manager import (
    is_owner_private_callback,
    is_owner_private_message,
    make_callback_handler,
    make_cancel_handler,
    make_start_handler,
)
from app.manager_views import (
    MANAGER_MENU_CALLBACK,
    MANAGER_NOOP_CALLBACK,
    MANAGER_VIEW_KEYS,
    ButtonSpec,
    Screen,
    parse_manager_callback,
    render_menu,
    view_callback,
)


def _message(
    *,
    user_id: int = 101,
    chat_id: int = 101,
    chat_type: str = "private",
) -> tuple[SimpleNamespace, list[tuple[str, object]]]:
    sent: list[tuple[str, object]] = []

    async def answer(text: str, reply_markup: object = None) -> None:
        sent.append((text, reply_markup))

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        answer=answer,
    )
    return message, sent


def _callback(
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


def test_menu_contains_all_eleven_sections_and_back_contract() -> None:
    screen = render_menu()
    callbacks = [button.callback_data for row in screen.rows for button in row]
    assert callbacks == [view_callback(key) for key in MANAGER_VIEW_KEYS]
    assert all(callback.startswith("mgr:view:") for callback in callbacks)
    assert parse_manager_callback(MANAGER_MENU_CALLBACK) == ("menu", 0)
    assert parse_manager_callback(view_callback("logs", 2)) == ("logs", 2)
    assert parse_manager_callback("mgr:view:unknown:0") is None
    assert parse_manager_callback("mgr:view:logs:-1") is None
    assert parse_manager_callback("other") is None


def test_access_check_requires_numeric_owner_in_private_chat() -> None:
    owner = _message(user_id=101, chat_id=101, chat_type="private")[0]
    other = _message(user_id=999, chat_id=999, chat_type="private")[0]
    group = _message(user_id=101, chat_id=-1001, chat_type="group")[0]
    string_id = _message(user_id="101", chat_id=101, chat_type="private")[0]  # type: ignore[arg-type]
    assert is_owner_private_message(owner, [101])
    assert not is_owner_private_message(other, [101])
    assert not is_owner_private_message(group, [101])
    assert not is_owner_private_message(string_id, [101])

    callback = _callback("mgr:menu", user_id=101, chat_id=101)[0]
    assert is_owner_private_callback(callback, [101])
    assert not is_owner_private_callback(_callback("mgr:menu", user_id=999, chat_id=999)[0], [101])
    assert not is_owner_private_callback(
        _callback("mgr:menu", user_id=101, chat_id=-1001, chat_type="group")[0],
        [101],
    )


def test_unlisted_user_and_group_message_get_no_response() -> None:
    start = make_start_handler([101])
    for message, sent in (
        _message(user_id=999, chat_id=999),
        _message(user_id=101, chat_id=-1001, chat_type="group"),
    ):
        asyncio.run(start(message))
        assert sent == []


def test_owner_start_and_cancel_show_menu_keyboard() -> None:
    start = make_start_handler([101])
    message, sent = _message()
    asyncio.run(start(message))
    assert len(sent) == 1
    text, markup = sent[0]
    assert "Manager bot" in text
    assert "Main menu" in text
    assert markup is not None

    cancel = make_cancel_handler([101])
    message, sent = _message()
    asyncio.run(cancel(message))
    assert len(sent) == 1
    assert "Cancelled" in sent[0][0]


def test_unlisted_user_button_press_gets_nothing_before_database_access() -> None:
    handler = make_callback_handler(
        None,  # type: ignore[arg-type]  # unauthorized path never touches the DB
        None,  # type: ignore[arg-type]
        [101],
    )
    callback, answers, edits = _callback("mgr:view:status:0", user_id=999, chat_id=999)
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert answers == []
    assert edits == []

    callback, answers, edits = _callback(
        "mgr:view:status:0", user_id=101, chat_id=-1001, chat_type="group"
    )
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert answers == []
    assert edits == []


def test_owner_callback_calls_shared_service_and_edits_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    calls: list[tuple[object, ...]] = []
    snapshot = object()

    def fake_snapshot(session_factory, base_settings, *, now):
        calls.append((session_factory, base_settings, now))
        return snapshot

    def fake_render(rendered_snapshot, view, page):
        assert rendered_snapshot is snapshot
        return Screen(
            text=f"rendered {view} {page}",
            rows=((ButtonSpec("Back", MANAGER_MENU_CALLBACK),),),
        )

    monkeypatch.setattr(manager_module, "collect_manager_snapshot", fake_snapshot)
    monkeypatch.setattr(manager_module, "render_screen", fake_render)
    handler = make_callback_handler(
        "session-factory",  # type: ignore[arg-type]
        "settings",  # type: ignore[arg-type]
        [101],
        clock=lambda: now,
        logger=logging.getLogger("test.m2.manager"),
    )
    callback, answers, edits = _callback("mgr:view:sources:1")
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert calls == [("session-factory", "settings", now)]
    assert edits == [("rendered sources 1", edits[0][1])]
    assert answers == [None]


def test_owner_menu_and_noop_callbacks_do_not_query_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_snapshot(*args: object, **kwargs: object) -> None:
        raise AssertionError("menu/noop must not query the database")

    monkeypatch.setattr(manager_module, "collect_manager_snapshot", fail_snapshot)
    handler = make_callback_handler(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        [101],
    )
    callback, answers, edits = _callback(MANAGER_MENU_CALLBACK)
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert "Main menu" in edits[0][0]
    assert answers == [None]

    callback, answers, edits = _callback(MANAGER_NOOP_CALLBACK)
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert edits == []
    assert answers == [None]


def test_callback_service_error_answers_but_does_not_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(manager_module, "collect_manager_snapshot", broken)
    handler = make_callback_handler(
        "session-factory",  # type: ignore[arg-type]
        "settings",  # type: ignore[arg-type]
        [101],
    )
    callback, answers, edits = _callback("mgr:view:status:0")
    asyncio.run(handler(callback))  # type: ignore[arg-type]
    assert edits == []
    assert answers == [manager_module.ERROR_ANSWER]


def test_manager_run_requires_token_and_owner_ids() -> None:
    async def call(settings: object) -> None:
        await manager_module.run_manager(settings, None)  # type: ignore[arg-type]

    settings = SimpleNamespace(manager_bot_token=None, effective_owner_ids=lambda: (101,))
    with pytest.raises(ValueError, match="MANAGER_BOT_TOKEN"):
        asyncio.run(call(settings))
    settings = SimpleNamespace(manager_bot_token="token", effective_owner_ids=lambda: ())
    with pytest.raises(ValueError, match="TELEGRAM_OWNER_IDS"):
        asyncio.run(call(settings))


def test_manager_run_uses_effective_owners_and_closes_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[bool] = []
    started: list[object] = []
    dispatcher_args: list[tuple[object, ...]] = []

    class FakeSession:
        async def close(self) -> None:
            closed.append(True)

    class FakeBot:
        def __init__(self, *, token: str, default: object) -> None:
            self.token = token
            self.default = default
            self.session = FakeSession()

    class FakeDispatcher:
        async def start_polling(self, bot: object, **kwargs: object) -> None:
            assert kwargs["handle_signals"] is False
            started.append(bot)

    async def fake_heartbeat_loop(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(3600)

    def fake_build_dispatcher(
        session_factory: object,
        base_settings: object,
        allowed: object,
        **kwargs: object,
    ) -> FakeDispatcher:
        dispatcher_args.append((session_factory, base_settings, allowed, kwargs.get("clock")))
        return FakeDispatcher()

    monkeypatch.setattr(manager_module, "Bot", FakeBot)
    monkeypatch.setattr(manager_module, "build_dispatcher", fake_build_dispatcher)
    monkeypatch.setattr(manager_module, "run_manager_heartbeat_loop", fake_heartbeat_loop)
    settings = SimpleNamespace(
        manager_bot_token="manager-token",
        effective_owner_ids=lambda: (101, 202),
    )
    asyncio.run(
        manager_module.run_manager(
            settings,  # type: ignore[arg-type]
            "session-factory",  # type: ignore[arg-type]
            log=logging.getLogger("test.m2.manager.run"),
        )
    )
    assert len(started) == 1
    assert isinstance(started[0], FakeBot)
    assert started[0].token == "manager-token"
    assert dispatcher_args[0][0] == "session-factory"
    assert dispatcher_args[0][1] is settings
    assert dispatcher_args[0][2] == frozenset({101, 202})
    assert closed == [True]
