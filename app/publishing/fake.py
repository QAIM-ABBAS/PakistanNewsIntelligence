"""In-memory publisher for tests."""

from __future__ import annotations

from app.publishing.base import OutgoingMessage, Publisher, PublishReceipt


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
