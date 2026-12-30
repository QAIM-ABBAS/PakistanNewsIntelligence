"""Unit tests for Phase M3 manager operation routes and confirmation screens."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.controls import ControlKey, is_effectively_paused, parse_control_key
from app.core.statuses import ItemStatus
from app.manager_operations import (
    CONFIRM_DROP,
    CONFIRM_MARK_SENT,
    CONFIRM_RESEND,
    ItemDetail,
)
from app.manager_views import (
    MANAGER_MENU_CALLBACK,
    cancel_confirm_callback,
    confirm_callback,
    control_callback,
    item_action_callback,
    item_callback,
    parse_manager_route,
    render_confirm_screen,
    view_callback,
)

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


def test_control_keys_and_effective_pause() -> None:
    assert parse_control_key("GLOBAL") is ControlKey.GLOBAL
    assert parse_control_key("send") is ControlKey.SEND
    with pytest.raises(ValueError, match="unknown pipeline control"):
        parse_control_key("unknown")
    assert is_effectively_paused({"global"}, "extract")
    assert is_effectively_paused({"extract"}, "extract")
    assert not is_effectively_paused({"extract"}, "write")
    assert not is_effectively_paused(set(), "fetch")


def test_operation_callback_routes_are_parsed_and_validated() -> None:
    assert parse_manager_route(MANAGER_MENU_CALLBACK).kind == "menu"
    assert parse_manager_route(view_callback("failed", 2)).view == "failed"
    route = parse_manager_route(item_callback(42, 3))
    assert route.kind == "item" and route.item_id == 42 and route.page == 3
    route = parse_manager_route(item_action_callback("resend", 42))
    assert route.kind == "action" and route.action == "resend" and route.item_id == 42
    route = parse_manager_route(control_callback("global"))
    assert route.kind == "control" and route.key == "global"
    route = parse_manager_route(confirm_callback("abcd1234"))
    assert route.kind == "confirm" and route.token == "abcd1234"
    route = parse_manager_route(cancel_confirm_callback("abcd1234"))
    assert route.kind == "cancel_confirm" and route.token == "abcd1234"

    for bad in (
        "mgr:item:0:0",
        "mgr:item:x:0",
        "mgr:act:unknown:1",
        "mgr:act:retry:0",
        "mgr:ctl:unknown",
        "mgr:confirm:bad token",
        "mgr:cfc:",
        "something-else",
    ):
        assert parse_manager_route(bad) is None


def _detail(status: ItemStatus = ItemStatus.SENDING) -> ItemDetail:
    return ItemDetail(
        item_id=7,
        source_id="fake-fa",
        source_name="Fake News",
        canonical_url="https://example.test/item",
        title="خبر آزمایشی",
        body_excerpt="body",
        body_origin="feed",
        language="fa",
        status=status,
        attempts=1,
        last_error="timeout",
        importance=4,
        category="politics",
        fetched_at=NOW,
        published_at=NOW,
        config_version_id=1,
        duplicate_of=None,
        output=None,
        publications=(),
        history=(),
        history_total=0,
        history_page=0,
        history_total_pages=1,
        active_channel="chan-a",
    )


@pytest.mark.parametrize(
    ("action", "expected_warning"),
    (
        (CONFIRM_DROP, "dropped"),
        (CONFIRM_MARK_SENT, "no message is sent"),
        (CONFIRM_RESEND, "duplicate post"),
    ),
)
def test_confirmation_screen_has_single_use_confirm_and_cancel_buttons(
    action: str, expected_warning: str
) -> None:
    screen = render_confirm_screen(_detail(), action, "token1234")
    assert expected_warning in screen.text
    assert "single-use" in screen.text
    callbacks = [button.callback_data for row in screen.rows for button in row]
    assert callbacks == [confirm_callback("token1234"), cancel_confirm_callback("token1234")]
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)
