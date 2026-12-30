"""Unit tests for Phase 6 templates and Telegram publisher/notifier (no network)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest

from app.publishing.base import DraftNotification, OutgoingMessage
from app.publishing.telegram import (
    TelegramAdminNotifier,
    TelegramDraftNotifier,
    TelegramError,
    TelegramPublisher,
)
from app.publishing.templates import (
    APPROVE_ACTION,
    REJECT_ACTION,
    approval_callback_data,
    format_decision_text,
    format_display_date,
    format_post_message,
    parse_approval_callback,
)

TOKEN = "123456:super-secret-token"
BASE_URL = "https://telegram.test"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_format_post_message_includes_summary_source_utc_date_and_link() -> None:
    event_at = datetime(2026, 12, 27, 7, 30, tzinfo=UTC)
    text = format_post_message(
        title="  عنوان خبر  ",
        summary="  خلاصه خبر  ",
        source_name="Fake News",
        url="https://example.test/news/1",
        event_at=event_at,
    )
    assert text == (
        "عنوان خبر\n\n"
        "خلاصه خبر\n\n"
        "منبع: Fake News\n"
        "تاریخ: 2026-12-27 07:30 UTC\n"
        "لینک: https://example.test/news/1"
    )


def test_headline_only_post_has_no_summary_section() -> None:
    event_at = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    for summary in (None, "", "   "):
        text = format_post_message(
            title="فقط تیتر",
            summary=summary,
            source_name="IRNA",
            url="https://example.test/2",
            event_at=event_at,
        )
        assert text.startswith("فقط تیتر\n\nمنبع: IRNA")
        assert "خلاصه" not in text
        assert "تاریخ: 2026-12-27 09:00 UTC" in text
        assert "لینک: https://example.test/2" in text


def test_format_display_date_converts_offsets_and_treats_naive_as_utc() -> None:
    tehran = timezone(timedelta(hours=3, minutes=30))
    assert format_display_date(datetime(2026, 12, 27, 12, 0, tzinfo=tehran)) == (
        "2026-12-27 08:30 UTC"
    )
    assert format_display_date(datetime(2026, 12, 27, 9, 0)) == "2026-12-27 09:00 UTC"


def test_format_decision_text_appends_status_and_actor() -> None:
    approved = format_decision_text("post body", approved=True, decided_by="101")
    rejected = format_decision_text("post body", approved=False, decided_by="202")
    assert approved == "post body\n\n✅ تأیید شد — 101"
    assert rejected == "post body\n\n❌ رد شد — 202"


def test_callback_data_roundtrip_and_validation() -> None:
    assert approval_callback_data(APPROVE_ACTION, 42) == "approve:42"
    assert approval_callback_data(REJECT_ACTION, 7) == "reject:7"
    assert parse_approval_callback("approve:42") == ("approve", 42)
    assert parse_approval_callback("reject:7") == ("reject", 7)
    for invalid in (
        None,
        "",
        "approve",
        "approve:",
        "approve:0",
        "approve:-1",
        "approve:abc",
        "approve:1:2",
        "delete:5",
        " approve:5",
    ):
        assert parse_approval_callback(invalid) is None
    with pytest.raises(ValueError, match="unknown approval action"):
        approval_callback_data("delete", 1)
    with pytest.raises(ValueError, match="positive integer"):
        approval_callback_data(APPROVE_ACTION, 0)
    with pytest.raises(ValueError, match="positive integer"):
        approval_callback_data(APPROVE_ACTION, True)


def test_telegram_publisher_posts_to_channel_and_returns_message_id() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    client = _client(handler)
    publisher = TelegramPublisher(token=TOKEN, base_url=BASE_URL, client=client)
    receipt = publisher.publish(OutgoingMessage(channel="-100123", text="سلام"))
    assert receipt.message_id == "77"
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(request.content) == {"chat_id": "-100123", "text": "سلام"}
    publisher.close()  # borrowed client is not closed
    assert not client.is_closed
    client.close()


def test_telegram_publisher_rejects_empty_text_and_invalid_construction() -> None:
    publisher = TelegramPublisher(
        token=TOKEN,
        base_url=BASE_URL,
        client=_client(lambda request: httpx.Response(200, json={"ok": True, "result": {}})),
    )
    with pytest.raises(TelegramError, match="empty"):
        publisher.publish(OutgoingMessage(channel="-100123", text="   "))
    with pytest.raises(ValueError, match="token"):
        TelegramPublisher(token="  ", client=_client(lambda request: httpx.Response(200)))
    with pytest.raises(ValueError, match="base URL"):
        TelegramPublisher(token=TOKEN, base_url="ftp://telegram.test")
    with pytest.raises(ValueError, match="timeout"):
        TelegramPublisher(token=TOKEN, timeout=0)


def test_telegram_api_error_is_reported_without_leaking_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": f"Bad Request: chat not found for {TOKEN}",
            },
        )

    publisher = TelegramPublisher(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    with pytest.raises(TelegramError, match="Bad Request: chat not found") as exc_info:
        publisher.publish(OutgoingMessage(channel="-100123", text="x"))
    assert "super-secret-token" not in str(exc_info.value)


def test_telegram_network_error_is_reported_without_leaking_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    publisher = TelegramPublisher(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    with pytest.raises(TelegramError, match="ConnectTimeout") as exc_info:
        publisher.publish(OutgoingMessage(channel="-100123", text="x"))
    assert "super-secret-token" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True


def test_telegram_publisher_rejects_missing_message_id() -> None:
    publisher = TelegramPublisher(
        token=TOKEN,
        base_url=BASE_URL,
        client=_client(
            lambda request: httpx.Response(200, json={"ok": True, "result": {"message_id": "x"}})
        ),
    )
    with pytest.raises(TelegramError, match="message_id"):
        publisher.publish(OutgoingMessage(channel="-100123", text="x"))


def test_telegram_draft_notifier_sends_approve_and_reject_buttons() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 55}})

    notifier = TelegramDraftNotifier(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    receipt = notifier.send_draft(
        chat_id="101", draft=DraftNotification(item_id=42, text="پیش‌نویس")
    )
    assert receipt.message_id == "55"
    request = requests[0]
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    payload = json.loads(request.content)
    assert payload["chat_id"] == "101"
    assert payload["text"] == "پیش‌نویس"
    keyboard = payload["reply_markup"]["inline_keyboard"]
    assert keyboard == [
        [
            {"text": "✅ تأیید", "callback_data": "approve:42"},
            {"text": "❌ رد", "callback_data": "reject:42"},
        ]
    ]


def test_telegram_draft_notifier_mark_decided_removes_buttons() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    notifier = TelegramDraftNotifier(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    notifier.mark_decided(chat_id="101", message_id="55", text="تأیید شد")
    request = requests[0]
    assert request.url.path == f"/bot{TOKEN}/editMessageText"
    assert json.loads(request.content) == {
        "chat_id": "101",
        "message_id": 55,
        "text": "تأیید شد",
        "reply_markup": {"inline_keyboard": []},
    }


def test_telegram_mark_decided_ignores_not_modified_and_rejects_bad_message_id() -> None:
    def not_modified(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message is not modified",
            },
        )

    notifier = TelegramDraftNotifier(token=TOKEN, base_url=BASE_URL, client=_client(not_modified))
    notifier.mark_decided(chat_id="101", message_id="55", text="same")
    with pytest.raises(TelegramError, match="not numeric"):
        notifier.mark_decided(chat_id="101", message_id="draft-1", text="x")
    with pytest.raises(TelegramError, match="positive"):
        notifier.mark_decided(chat_id="101", message_id="0", text="x")


def test_telegram_admin_notifier_sends_plain_alert_and_rejects_empty_text() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 88}})

    notifier = TelegramAdminNotifier(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    message_id = notifier.send_message(chat_id="-100999", text="[ALERT] source silent")
    assert message_id == "88"
    request = requests[0]
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(request.content) == {
        "chat_id": "-100999",
        "text": "[ALERT] source silent",
    }
    with pytest.raises(TelegramError, match="empty"):
        notifier.send_message(chat_id="-100999", text="   ")


def test_telegram_mark_decided_raises_other_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message to edit not found",
            },
        )

    notifier = TelegramDraftNotifier(token=TOKEN, base_url=BASE_URL, client=_client(handler))
    with pytest.raises(TelegramError, match="message to edit not found"):
        notifier.mark_decided(chat_id="101", message_id="55", text="x")
