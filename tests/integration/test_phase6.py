"""Phase 6 approval and publishing: bot drafts, authorization, auto mode, no double posts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.publishing import PublishingMode
from app.core.statuses import ItemStatus
from app.db.models import ApprovalNotification, Publication
from app.entrypoints.bot import make_decision_handler, run_bot_cycle
from app.pipeline.approve import handle_approval_callback
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import run_automatic_stages
from app.pipeline.select import SelectStage
from app.pipeline.send import stuck_sending_item_ids
from app.pipeline.write import WriteStage
from app.publishing.base import OutgoingMessage, PublishReceipt
from app.publishing.fake import FakeDraftNotifier, FakePublisher
from tests.integration.helpers import NOW, TEST_CHANNEL, fetch_item, seed_item, seed_source

PUBLISHED_AT = datetime(2026, 12, 27, 7, 30, tzinfo=UTC)
APPROVERS = (101, 102)


def _ready_item(
    session_factory: sessionmaker[Session],
    *,
    url: str = "https://example.test/news/1",
    title: str = "خبر آزمایشی پاکستان",
    body: str | None = "متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
    published_at: datetime | None = PUBLISHED_AT,
    fetched_at: datetime = NOW,
) -> int:
    item = seed_item(
        session_factory,
        url=url,
        title=title,
        body=body,
        published_at=published_at,
        fetched_at=fetched_at,
    )
    outcomes = run_automatic_stages(
        session_factory,
        ai=FakeAIProvider(),
        stages=(ExtractStage(), DedupeStage(), SelectStage(), WriteStage()),
        now=NOW,
    )
    assert outcomes and all(outcome.error is None for outcome in outcomes)
    assert fetch_item(session_factory, item.id).status == ItemStatus.READY
    return item.id


def _approve(
    session_factory: sessionmaker[Session],
    notifier: FakeDraftNotifier,
    item_id: int,
    *,
    user_id: int = 101,
    chat_id: int | str | None = None,
    message_id: str = "draft-1",
):
    return handle_approval_callback(
        session_factory,
        notifier,
        callback_data=f"approve:{item_id}",
        user_id=user_id,
        allowed_user_ids=APPROVERS,
        channel=TEST_CHANNEL,
        chat_id=chat_id if chat_id is not None else user_id,
        message_id=message_id,
    )


def test_approval_flow_sends_drafts_once_authorizes_and_publishes_once(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier()
    publisher = FakePublisher()

    first = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert [outcome.item_id for outcome in first.submitted] == [item_id]
    assert first.submitted[0].status == ItemStatus.PENDING_APPROVAL
    assert fetch_item(session_factory, item_id).status == ItemStatus.PENDING_APPROVAL
    assert first.sends == ()
    assert publisher.sent == []
    assert len(notifier.sent) == 2
    assert {sent.chat_id for sent in notifier.sent} == {"101", "102"}
    for sent in notifier.sent:
        assert sent.draft.item_id == item_id
        assert "خبر آزمایشی پاکستان" in sent.draft.text
        assert "خلاصه آزمایشی" in sent.draft.text
        assert "Fake News" in sent.draft.text
        assert "تاریخ: 2026-12-27 07:30 UTC" in sent.draft.text
        assert "لینک: https://example.test/news/1" in sent.draft.text
    assert first.notifications and all(n.error is None for n in first.notifications)
    with session_factory() as session:
        notifications = list(session.scalars(select(ApprovalNotification)))
        assert len(notifications) == 2
        assert {notification.approver_id for notification in notifications} == {"101", "102"}
        assert all(notification.message_id.startswith("draft-") for notification in notifications)
        assert all(notification.sent_at == NOW for notification in notifications)

    # Restart: fresh notifier/publisher does not resend drafts or publish.
    restarted_notifier = FakeDraftNotifier()
    restarted_publisher = FakePublisher()
    second = run_bot_cycle(
        session_factory,
        publisher=restarted_publisher,
        notifier=restarted_notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert second.submitted == ()
    assert second.notifications == ()
    assert second.sends == ()
    assert restarted_notifier.sent == []
    assert restarted_publisher.sent == []

    # An unlisted user cannot approve.
    denied = handle_approval_callback(
        session_factory,
        restarted_notifier,
        callback_data=f"approve:{item_id}",
        user_id=999,
        allowed_user_ids=APPROVERS,
        channel=TEST_CHANNEL,
        chat_id=999,
        message_id="draft-1",
    )
    assert denied.authorised is False
    assert denied.status is None
    assert denied.error is not None
    assert fetch_item(session_factory, item_id).status == ItemStatus.PENDING_APPROVAL
    assert restarted_notifier.edits == []
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 0

    # A listed approver taps Approve.
    approved = _approve(session_factory, restarted_notifier, item_id, user_id=101)
    assert approved.authorised is True
    assert approved.error is None
    assert approved.status == ItemStatus.APPROVED
    assert fetch_item(session_factory, item_id).status == ItemStatus.APPROVED
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.approved_by == "101"
        assert publication.message_id is None
        assert publication.sent_at is None
    assert len(restarted_notifier.edits) == 1
    edit_chat, edit_message, edit_text = restarted_notifier.edits[0]
    assert edit_chat == "101"
    assert edit_message == "draft-1"
    assert "تأیید شد" in edit_text
    assert "101" in edit_text
    assert "Fake News" in edit_text

    # Double tap from another listed approver: still one publication, first approver kept.
    again = _approve(
        session_factory,
        restarted_notifier,
        item_id,
        user_id=102,
        chat_id=102,
        message_id="draft-2",
    )
    assert again.authorised is True
    assert again.error is None
    assert again.status == ItemStatus.APPROVED
    with session_factory() as session:
        publications = list(session.scalars(select(Publication)))
        assert len(publications) == 1
        assert publications[0].approved_by == "101"

    # The next cycle publishes once with source, date and link.
    published = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert published.submitted == ()
    assert [outcome.status for outcome in published.sends] == [ItemStatus.PUBLISHED]
    assert len(publisher.sent) == 1
    message = publisher.sent[0]
    assert message.channel == TEST_CHANNEL
    assert "خبر آزمایشی پاکستان" in message.text
    assert "خلاصه آزمایشی" in message.text
    assert "Fake News" in message.text
    assert "تاریخ: 2026-12-27 07:30 UTC" in message.text
    assert "لینک: https://example.test/news/1" in message.text
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.message_id == "fake-1"
        assert publication.sent_at == NOW
        assert publication.approved_by == "101"

    # Late taps, more cycles and a restart with a fresh publisher never double post.
    late = _approve(session_factory, restarted_notifier, item_id, user_id=101)
    assert late.status == ItemStatus.PUBLISHED
    final_publisher = FakePublisher()
    final_notifier = FakeDraftNotifier()
    final = run_bot_cycle(
        session_factory,
        publisher=final_publisher,
        notifier=final_notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert final.sends == ()
    assert final.notifications == ()
    assert final_publisher.sent == []
    assert final_notifier.sent == []
    assert len(publisher.sent) == 1
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 1


def test_reject_callback_blocks_publishing_and_is_idempotent(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier()
    publisher = FakePublisher()
    run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )

    rejected = handle_approval_callback(
        session_factory,
        notifier,
        callback_data=f"reject:{item_id}",
        user_id=101,
        allowed_user_ids=APPROVERS,
        channel=TEST_CHANNEL,
        chat_id=101,
        message_id="draft-1",
    )
    assert rejected.authorised is True
    assert rejected.error is None
    assert rejected.status == ItemStatus.REJECTED
    stored = fetch_item(session_factory, item_id)
    assert stored.status == ItemStatus.REJECTED
    assert stored.last_error is not None and "rejected by 101" in stored.last_error
    assert len(notifier.edits) == 1
    assert "رد شد" in notifier.edits[0][2]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 0

    # Double reject is harmless.
    again = handle_approval_callback(
        session_factory,
        notifier,
        callback_data=f"reject:{item_id}",
        user_id=101,
        allowed_user_ids=APPROVERS,
        channel=TEST_CHANNEL,
        chat_id=101,
        message_id="draft-1",
    )
    assert again.authorised is True
    assert again.error is None
    assert again.status == ItemStatus.REJECTED

    # Approve after reject cannot override it.
    override = _approve(session_factory, notifier, item_id, user_id=101)
    assert override.authorised is True
    assert override.error is not None
    assert override.status is None
    assert fetch_item(session_factory, item_id).status == ItemStatus.REJECTED

    cycle = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert cycle.sends == ()
    assert publisher.sent == []
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 0
        assert session.scalar(select(func.count()).select_from(ApprovalNotification)) == 2


def test_publish_error_leaves_sending_and_restart_never_double_posts(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier()
    run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert _approve(session_factory, notifier, item_id, user_id=101).status == ItemStatus.APPROVED

    class DeliverThenTimeoutPublisher(FakePublisher):
        """Simulates Telegram delivering the post but timing out before the reply."""

        def publish(self, message: OutgoingMessage) -> PublishReceipt:
            self.sent.append(message)
            raise RuntimeError("telegram timeout after send")

    failing = DeliverThenTimeoutPublisher()
    failed_cycle = run_bot_cycle(
        session_factory,
        publisher=failing,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert len(failed_cycle.sends) == 1
    assert failed_cycle.sends[0].status == ItemStatus.SENDING
    assert failed_cycle.sends[0].error is not None
    assert "telegram timeout" in failed_cycle.sends[0].error
    assert len(failing.sent) == 1
    stored = fetch_item(session_factory, item_id)
    assert stored.status == ItemStatus.SENDING
    assert stored.attempts == 1
    assert stored.next_retry_at is None
    assert stored.last_error is not None and "telegram timeout" in stored.last_error
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.message_id is None
        assert publication.sent_at is None

    # Restart with a healthy publisher and fresh notifier: never resend or repost.
    healthy = FakePublisher()
    fresh_notifier = FakeDraftNotifier()
    restarted = run_bot_cycle(
        session_factory,
        publisher=healthy,
        notifier=fresh_notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert restarted.submitted == ()
    assert restarted.notifications == ()
    assert restarted.sends == ()
    assert healthy.sent == []
    assert fresh_notifier.sent == []
    assert fetch_item(session_factory, item_id).status == ItemStatus.SENDING
    assert stuck_sending_item_ids(session_factory) == [item_id]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 1
        assert session.scalar(select(func.count()).select_from(ApprovalNotification)) == 1


def test_auto_mode_publishes_once_without_notifying_approvers(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    publisher = FakePublisher()
    notifier = FakeDraftNotifier()

    first = run_bot_cycle(
        session_factory,
        publisher=publisher,
        mode=PublishingMode.AUTO,
        channel=TEST_CHANNEL,
        notifier=None,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert [outcome.status for outcome in first.submitted] == [ItemStatus.APPROVED]
    assert first.notifications == ()
    assert [outcome.status for outcome in first.sends] == [ItemStatus.PUBLISHED]
    assert len(publisher.sent) == 1
    assert notifier.sent == []
    message = publisher.sent[0]
    assert "Fake News" in message.text
    assert "تاریخ: 2026-12-27 07:30 UTC" in message.text
    assert "لینک: https://example.test/news/1" in message.text
    with session_factory() as session:
        publication = session.scalars(select(Publication)).one()
        assert publication.approved_by == "auto"
        assert publication.message_id == "fake-1"
        assert publication.sent_at == NOW
        assert session.scalar(select(func.count()).select_from(ApprovalNotification)) == 0

    restarted_publisher = FakePublisher()
    second = run_bot_cycle(
        session_factory,
        publisher=restarted_publisher,
        mode=PublishingMode.AUTO,
        channel=TEST_CHANNEL,
        notifier=notifier,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert second.submitted == ()
    assert second.notifications == ()
    assert second.sends == ()
    assert restarted_publisher.sent == []
    assert fetch_item(session_factory, item_id).status == ItemStatus.PUBLISHED
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Publication)) == 1


def test_failed_draft_is_retried_and_successful_approver_is_not_resent(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier(fail_chat_ids={"102"})
    publisher = FakePublisher()

    first = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert fetch_item(session_factory, item_id).status == ItemStatus.PENDING_APPROVAL
    assert [sent.chat_id for sent in notifier.sent] == ["101"]
    errors = [outcome for outcome in first.notifications if outcome.error is not None]
    assert [outcome.approver_id for outcome in errors] == ["102"]
    with session_factory() as session:
        notifications = list(session.scalars(select(ApprovalNotification)))
        assert [notification.approver_id for notification in notifications] == ["101"]

    notifier.fail_chat_ids.clear()
    second = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert [sent.chat_id for sent in notifier.sent] == ["101", "102"]
    assert [outcome.approver_id for outcome in second.notifications] == ["102"]
    assert all(outcome.error is None for outcome in second.notifications)

    third = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=APPROVERS,
        now=NOW,
    )
    assert third.notifications == ()
    assert len(notifier.sent) == 2
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ApprovalNotification)) == 2


def test_draft_edit_failure_does_not_undo_approval(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier()
    run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    notifier.edit_fail_times = 1
    approved = _approve(session_factory, notifier, item_id, user_id=101)
    assert approved.authorised is True
    assert approved.error is None
    assert approved.status == ItemStatus.APPROVED
    assert notifier.edits == []

    publisher = FakePublisher()
    cycle = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert [outcome.status for outcome in cycle.sends] == [ItemStatus.PUBLISHED]
    assert len(publisher.sent) == 1


def test_headline_only_item_uses_fetched_date_and_has_no_summary(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(
        session_factory,
        url="https://example.test/news/headline",
        title="Headline only Pakistan",
        body=None,
        published_at=None,
        fetched_at=NOW,
    )
    notifier = FakeDraftNotifier()
    publisher = FakePublisher()
    run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert len(notifier.sent) == 1
    draft_text = notifier.sent[0].draft.text
    assert "Headline only Pakistan" in draft_text
    assert "Fake News" in draft_text
    assert "تاریخ: 2026-12-27 09:00 UTC" in draft_text
    assert "لینک: https://example.test/news/headline" in draft_text
    assert "خلاصه" not in draft_text

    assert _approve(session_factory, notifier, item_id, user_id=101).status == ItemStatus.APPROVED
    cycle = run_bot_cycle(
        session_factory,
        publisher=publisher,
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    assert [outcome.status for outcome in cycle.sends] == [ItemStatus.PUBLISHED]
    assert len(publisher.sent) == 1
    text = publisher.sent[0].text
    assert "Headline only Pakistan" in text
    assert "2026-12-27 09:00 UTC" in text
    assert "https://example.test/news/headline" in text
    assert "خلاصه" not in text


def test_aiogram_decision_handler_authorizes_and_updates_message(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item_id = _ready_item(session_factory)
    notifier = FakeDraftNotifier()
    run_bot_cycle(
        session_factory,
        publisher=FakePublisher(),
        notifier=notifier,
        mode=PublishingMode.APPROVAL,
        channel=TEST_CHANNEL,
        approver_ids=(101,),
        now=NOW,
    )
    handler = make_decision_handler(
        session_factory, notifier, allowed_user_ids=[101], channel=TEST_CHANNEL
    )
    answers: list[str | None] = []

    async def answer(text: str | None = None, **kwargs) -> None:
        answers.append(text)

    unauthorized = SimpleNamespace(
        data=f"approve:{item_id}",
        from_user=SimpleNamespace(id=999),
        message=SimpleNamespace(chat=SimpleNamespace(id=999), message_id=1),
        answer=answer,
    )
    asyncio.run(handler(unauthorized))  # type: ignore[arg-type]
    assert answers[-1] == "شما مجاز به این اقدام نیستید."
    assert fetch_item(session_factory, item_id).status == ItemStatus.PENDING_APPROVAL

    authorized = SimpleNamespace(
        data=f"reject:{item_id}",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(chat=SimpleNamespace(id=101), message_id=77),
        answer=answer,
    )
    asyncio.run(handler(authorized))  # type: ignore[arg-type]
    assert answers[-1] == "❌ رد شد."
    assert fetch_item(session_factory, item_id).status == ItemStatus.REJECTED
    assert len(notifier.edits) == 1
    assert notifier.edits[0][0] == "101"
    assert notifier.edits[0][1] == "77"
