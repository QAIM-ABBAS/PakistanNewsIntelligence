"""Sending rules: `sending` is persisted first, failures stay flagged, never auto-resent."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.statuses import ItemStatus
from app.db.models import Publication
from app.db.repositories import Repositories
from app.pipeline.approve import approve_item
from app.pipeline.runner import run_automatic_stages
from app.pipeline.send import send_approved, stuck_sending_item_ids
from app.publishing.base import OutgoingMessage, PublishReceipt
from app.publishing.fake import FakePublisher
from tests.integration.helpers import (
    TEST_APPROVER,
    TEST_CHANNEL,
    fetch_item,
    seed_item,
    seed_source,
)


def _approved_item(session_factory: sessionmaker[Session]) -> int:
    seed_source(session_factory)
    item = seed_item(session_factory)
    run_automatic_stages(session_factory, ai=FakeAIProvider())
    approve_item(session_factory, item.id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)
    assert fetch_item(session_factory, item.id).status == ItemStatus.APPROVED
    return item.id


def test_publish_error_leaves_item_in_sending_for_a_human(
    session_factory: sessionmaker[Session],
) -> None:
    item_id = _approved_item(session_factory)

    class SendThenTimeoutPublisher(FakePublisher):
        """Simulates Telegram delivering the post but timing out before the reply."""

        def publish(self, message: OutgoingMessage) -> PublishReceipt:
            self.sent.append(message)
            raise RuntimeError("telegram timeout after send")

    first_publisher = SendThenTimeoutPublisher()
    outcomes = send_approved(session_factory, first_publisher, channel=TEST_CHANNEL)
    assert len(outcomes) == 1
    assert outcomes[0].status == ItemStatus.SENDING
    assert outcomes[0].error is not None and "telegram timeout" in outcomes[0].error
    assert outcomes[0].message_id is None
    assert len(first_publisher.sent) == 1  # it may already be live

    stored = fetch_item(session_factory, item_id)
    assert stored.status == ItemStatus.SENDING
    assert stored.attempts == 1
    assert stored.next_retry_at is None
    assert stored.last_error is not None and "telegram timeout" in stored.last_error
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.message_id is None
        assert publication.sent_at is None
        assert publication.approved_by == TEST_APPROVER

    # Never resent automatically, even with a healthy publisher.
    healthy_publisher = FakePublisher()
    assert send_approved(session_factory, healthy_publisher, channel=TEST_CHANNEL) == []
    assert healthy_publisher.sent == []
    assert run_automatic_stages(session_factory, ai=FakeAIProvider()) == []
    assert fetch_item(session_factory, item_id).status == ItemStatus.SENDING

    # Flagged for a human review.
    assert stuck_sending_item_ids(session_factory) == [item_id]
    with session_factory() as session:
        repos = Repositories.for_session(session)
        assert [item.id for item in repos.items.stuck_in_sending()] == [item_id]


def test_item_left_in_sending_by_a_crash_is_not_resent(
    session_factory: sessionmaker[Session],
) -> None:
    item_id = _approved_item(session_factory)

    # Simulate a crash right after `sending` was committed and before publishing.
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.get(item_id)
        assert item is not None
        repos.items.transition(item, ItemStatus.SENDING)

    publisher = FakePublisher()
    assert send_approved(session_factory, publisher, channel=TEST_CHANNEL) == []
    assert publisher.sent == []
    assert fetch_item(session_factory, item_id).status == ItemStatus.SENDING
    assert stuck_sending_item_ids(session_factory) == [item_id]
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.message_id is None
        assert publication.sent_at is None
