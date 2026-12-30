"""In-memory publisher and draft notifier for tests."""

from __future__ import annotations

from dataclasses import dataclass

from app.publishing.base import (
    AdminNotifier,
    DraftNotification,
    DraftNotifier,
    DraftReceipt,
    OutgoingMessage,
    Publisher,
    PublishReceipt,
)


@dataclass(frozen=True, slots=True)
class SentDraft:
    chat_id: str
    draft: DraftNotification


class FakePublisher(Publisher):
    def __init__(self, *, fail_times: int = 0, error: Exception | None = None) -> None:
        self.fail_times = fail_times
        self.error = error or RuntimeError("fake publisher failure")
        self.sent: list[OutgoingMessage] = []
        self._next_id = 0

    def publish(self, message: OutgoingMessage) -> PublishReceipt:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
        self.sent.append(message)
        self._next_id += 1
        return PublishReceipt(message_id=f"fake-{self._next_id}")


class FakeDraftNotifier(DraftNotifier):
    def __init__(
        self,
        *,
        fail_times: int = 0,
        error: Exception | None = None,
        fail_chat_ids: set[str] | None = None,
        edit_fail_times: int = 0,
        edit_error: Exception | None = None,
    ) -> None:
        self.fail_times = fail_times
        self.error = error or RuntimeError("fake notifier failure")
        self.fail_chat_ids = set(fail_chat_ids or ())
        self.edit_fail_times = edit_fail_times
        self.edit_error = edit_error or RuntimeError("fake notifier edit failure")
        self.sent: list[SentDraft] = []
        self.edits: list[tuple[str, str, str]] = []
        self._next_id = 0

    def send_draft(self, *, chat_id: str, draft: DraftNotification) -> DraftReceipt:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
        if chat_id in self.fail_chat_ids:
            raise self.error
        self.sent.append(SentDraft(chat_id=chat_id, draft=draft))
        self._next_id += 1
        return DraftReceipt(message_id=f"draft-{self._next_id}")

    def mark_decided(self, *, chat_id: str, message_id: str, text: str) -> None:
        if self.edit_fail_times > 0:
            self.edit_fail_times -= 1
            raise self.edit_error
        self.edits.append((chat_id, message_id, text))


@dataclass(frozen=True, slots=True)
class SentAdminMessage:
    chat_id: str
    text: str


class FakeAdminNotifier(AdminNotifier):
    def __init__(
        self,
        *,
        fail_times: int = 0,
        error: Exception | None = None,
        fail_chat_ids: set[str] | None = None,
    ) -> None:
        self.fail_times = fail_times
        self.error = error or RuntimeError("fake admin notifier failure")
        self.fail_chat_ids = set(fail_chat_ids or ())
        self.sent: list[SentAdminMessage] = []
        self._next_id = 0

    def send_message(self, *, chat_id: str, text: str) -> str:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error
        if chat_id in self.fail_chat_ids:
            raise self.error
        self.sent.append(SentAdminMessage(chat_id=chat_id, text=text))
        self._next_id += 1
        return f"admin-{self._next_id}"
