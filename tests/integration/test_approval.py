"""Approval and rejection transitions."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.statuses import ItemStatus
from app.db.models import Publication
from app.pipeline.approve import ApprovalError, approve_item, reject_item
from app.pipeline.runner import run_automatic_stages
from app.pipeline.send import send_approved
from app.publishing.fake import FakePublisher
from tests.integration.helpers import (
    TEST_APPROVER,
    TEST_CHANNEL,
    fetch_item,
    seed_item,
    seed_source,
)


def _pending_item(session_factory: sessionmaker[Session]) -> int:
    seed_source(session_factory)
    item = seed_item(session_factory)
    run_automatic_stages(session_factory, ai=FakeAIProvider())
    assert fetch_item(session_factory, item.id).status == ItemStatus.PENDING_APPROVAL
    return item.id


def test_approve_requires_pending_approval_and_summary_output(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    no_output = seed_item(session_factory, status=ItemStatus.PENDING_APPROVAL)
    with pytest.raises(ApprovalError, match="no summary output"):
        approve_item(
            session_factory,
            no_output.id,
            approved_by=TEST_APPROVER,
            channel=TEST_CHANNEL,
        )
    assert fetch_item(session_factory, no_output.id).status == ItemStatus.PENDING_APPROVAL

    fresh = seed_item(session_factory, url="https://example.test/news/2", status=ItemStatus.NEW)
    with pytest.raises(ApprovalError, match="not pending_approval"):
        approve_item(session_factory, fresh.id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)
    assert fetch_item(session_factory, fresh.id).status == ItemStatus.NEW

    with pytest.raises(LookupError, match="not found"):
        approve_item(session_factory, 999_999, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)


def test_reject_moves_to_rejected_and_is_idempotent(
    session_factory: sessionmaker[Session],
) -> None:
    item_id = _pending_item(session_factory)

    rejected = reject_item(
        session_factory,
        item_id,
        rejected_by=TEST_APPROVER,
        reason="not relevant",
    )
    assert rejected.status == ItemStatus.REJECTED
    stored = fetch_item(session_factory, item_id)
    assert stored.status == ItemStatus.REJECTED
    assert stored.last_error is not None
    assert "rejected by owner-1: not relevant" in stored.last_error

    # Second tap is harmless.
    again = reject_item(session_factory, item_id, rejected_by=TEST_APPROVER)
    assert again.status == ItemStatus.REJECTED
    assert fetch_item(session_factory, item_id).status == ItemStatus.REJECTED

    # A rejected item can never be approved or sent.
    with pytest.raises(ApprovalError, match="not pending_approval"):
        approve_item(session_factory, item_id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)
    publisher = FakePublisher()
    assert send_approved(session_factory, publisher, channel=TEST_CHANNEL) == []
    assert publisher.sent == []
    with session_factory() as session:
        assert list(session.scalars(select(Publication))) == []


def test_approval_for_another_channel_is_rejected(
    session_factory: sessionmaker[Session],
) -> None:
    item_id = _pending_item(session_factory)
    approve_item(session_factory, item_id, approved_by=TEST_APPROVER, channel="channel-a")
    with pytest.raises(ApprovalError, match="another channel"):
        approve_item(session_factory, item_id, approved_by=TEST_APPROVER, channel="channel-b")
    with session_factory() as session:
        publications = list(session.scalars(select(Publication)))
        assert len(publications) == 1
        assert publications[0].channel == "channel-a"
    assert fetch_item(session_factory, item_id).status == ItemStatus.APPROVED
