"""Publisher interface. Pipeline code depends only on this interface."""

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
