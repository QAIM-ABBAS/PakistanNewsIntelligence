"""Telegram Bot API publisher and approver notifier (synchronous httpx)."""

from __future__ import annotations

import httpx

from app.publishing.base import (
    AdminNotifier,
    DraftNotification,
    DraftNotifier,
    DraftReceipt,
    OutgoingMessage,
    Publisher,
    PublishReceipt,
)
from app.publishing.templates import (
    APPROVE_ACTION,
    REJECT_ACTION,
    approval_callback_data,
)

DEFAULT_API_BASE_URL = "https://api.telegram.org"
DEFAULT_TIMEOUT_SECONDS = 30.0


class TelegramError(RuntimeError):
    """A Telegram Bot API request failed or returned an invalid response."""


class _TelegramApi:
    """Minimal Bot API client. Never includes the token in error messages."""

    def __init__(
        self,
        *,
        token: str,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
    ) -> None:
        if not token or not token.strip():
            raise ValueError("Telegram bot token is required")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("Telegram API base URL must start with http:// or https://")
        if timeout <= 0:
            raise ValueError("Telegram timeout must be > 0")
        self._token = token.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    def set_timeout(self, timeout: float) -> None:
        if timeout <= 0:
            raise ValueError("Telegram timeout must be > 0")
        self._timeout = timeout

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _post(self, method: str, payload: dict[str, object]) -> object:
        url = f"{self._base_url}/bot{self._token}/{method}"
        try:
            response = self._client.post(url, json=payload, timeout=self._timeout)
        except httpx.HTTPError as exc:
            # Suppress the chained exception: its request URL contains the token.
            raise TelegramError(f"Telegram {method} request failed: {type(exc).__name__}") from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code == 200 and isinstance(data, dict) and data.get("ok") is True:
            return data.get("result")

        description = ""
        error_code: object = response.status_code
        if isinstance(data, dict):
            raw_description = data.get("description")
            if isinstance(raw_description, str):
                description = raw_description.replace(self._token, "<token>").strip()[:300]
            raw_code = data.get("error_code")
            if isinstance(raw_code, int) and not isinstance(raw_code, bool):
                error_code = raw_code
        if method == "editMessageText" and "message is not modified" in description.lower():
            return None
        detail = description or "unexpected response"
        raise TelegramError(f"Telegram {method} failed ({error_code}): {detail}")

    def send_message(self, payload: dict[str, object]) -> str:
        result = self._post("sendMessage", payload)
        if not isinstance(result, dict):
            raise TelegramError("Telegram sendMessage returned no message")
        message_id = result.get("message_id")
        if isinstance(message_id, bool) or not isinstance(message_id, int):
            raise TelegramError("Telegram sendMessage returned no message_id")
        return str(message_id)

    def edit_message_text(self, payload: dict[str, object]) -> None:
        self._post("editMessageText", payload)


class TelegramPublisher(Publisher):
    """Posts messages to a Telegram channel through the Bot API."""

    def __init__(
        self,
        *,
        token: str,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
    ) -> None:
        self._api = _TelegramApi(token=token, base_url=base_url, timeout=timeout, client=client)

    def set_timeout(self, timeout: float) -> None:
        self._api.set_timeout(timeout)

    def close(self) -> None:
        self._api.close()

    def __enter__(self) -> TelegramPublisher:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def publish(self, message: OutgoingMessage) -> PublishReceipt:
        if not message.text.strip():
            raise TelegramError("refusing to publish an empty Telegram message")
        message_id = self._api.send_message({"chat_id": message.channel, "text": message.text})
        return PublishReceipt(message_id=message_id)


class TelegramDraftNotifier(DraftNotifier):
    """Sends approval drafts with inline buttons and edits them after decisions."""

    def __init__(
        self,
        *,
        token: str,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
    ) -> None:
        self._api = _TelegramApi(token=token, base_url=base_url, timeout=timeout, client=client)

    def set_timeout(self, timeout: float) -> None:
        self._api.set_timeout(timeout)

    def close(self) -> None:
        self._api.close()

    def __enter__(self) -> TelegramDraftNotifier:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def send_draft(self, *, chat_id: str, draft: DraftNotification) -> DraftReceipt:
        if not draft.text.strip():
            raise TelegramError("refusing to send an empty Telegram draft")
        keyboard = {
            "inline_keyboard": [
                [
                    {
                        "text": "✅ تأیید",
                        "callback_data": approval_callback_data(APPROVE_ACTION, draft.item_id),
                    },
                    {
                        "text": "❌ رد",
                        "callback_data": approval_callback_data(REJECT_ACTION, draft.item_id),
                    },
                ]
            ]
        }
        message_id = self._api.send_message(
            {"chat_id": chat_id, "text": draft.text, "reply_markup": keyboard}
        )
        return DraftReceipt(message_id=message_id)

    def mark_decided(self, *, chat_id: str, message_id: str, text: str) -> None:
        try:
            numeric_message_id = int(message_id)
        except (TypeError, ValueError):
            raise TelegramError("Telegram message id is not numeric") from None
        if numeric_message_id <= 0:
            raise TelegramError("Telegram message id must be positive")
        self._api.edit_message_text(
            {
                "chat_id": chat_id,
                "message_id": numeric_message_id,
                "text": text,
                "reply_markup": {"inline_keyboard": []},
            }
        )


class TelegramAdminNotifier(AdminNotifier):
    """Sends plain-text operational alerts to configured admin Telegram chats."""

    def __init__(
        self,
        *,
        token: str,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
    ) -> None:
        self._api = _TelegramApi(token=token, base_url=base_url, timeout=timeout, client=client)

    def set_timeout(self, timeout: float) -> None:
        self._api.set_timeout(timeout)

    def close(self) -> None:
        self._api.close()

    def __enter__(self) -> TelegramAdminNotifier:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def send_message(self, *, chat_id: str, text: str) -> str:
        if not text.strip():
            raise TelegramError("refusing to send an empty admin alert")
        return self._api.send_message({"chat_id": chat_id, "text": text})
