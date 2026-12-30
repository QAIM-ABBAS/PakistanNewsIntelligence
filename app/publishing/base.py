"""Publisher and draft-notifier interfaces. Pipeline code depends only on these."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OutgoingMessage:
    channel: str
    text: str


@dataclass(frozen=True, slots=True)
class PublishReceipt:
    message_id: str


class Publisher(ABC):
    """Interface every publishing backend implements."""

    @abstractmethod
    def publish(self, message: OutgoingMessage) -> PublishReceipt:
        """Send the message to the channel and return the channel's message id."""


@dataclass(frozen=True, slots=True)
class DraftNotification:
    item_id: int
    text: str


@dataclass(frozen=True, slots=True)
class DraftReceipt:
    message_id: str


class DraftNotifier(ABC):
    """Sends drafts to approvers and updates the message after a decision."""

    @abstractmethod
    def send_draft(self, *, chat_id: str, draft: DraftNotification) -> DraftReceipt:
        """Send a draft with Approve/Reject buttons and return the message id."""

    @abstractmethod
    def mark_decided(self, *, chat_id: str, message_id: str, text: str) -> None:
        """Replace the draft text and remove its action buttons."""


class AdminNotifier(ABC):
    """Sends operational admin alerts to a Telegram chat."""

    @abstractmethod
    def send_message(self, *, chat_id: str, text: str) -> str:
        """Send a plain-text admin message and return its message id."""
