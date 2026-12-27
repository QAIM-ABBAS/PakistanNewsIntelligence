"""End-to-end Phase 1 tests: fakes drive an item through the full status flow."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.fake import FakeAIProvider
from app.core.statuses import MAIN_FLOW, BodyOrigin, ItemStatus, OutputKind
from app.db.models import Item, Output, Publication
from app.db.repositories import Repositories
from app.pipeline.approve import approve_item
from app.pipeline.dedupe import DedupeStage
from app.pipeline.extract import ExtractStage
from app.pipeline.runner import run_automatic_stages, run_stage_once
from app.pipeline.select import SelectStage
from app.pipeline.send import send_approved
from app.pipeline.submit import SubmitStage
from app.pipeline.write import WriteStage
from app.publishing.base import OutgoingMessage, PublishReceipt
from app.publishing.fake import FakePublisher
from app.sources.base import RawItem
from app.sources.fake import FakeSource
from tests.integration.helpers import (
    NOW,
    TEST_APPROVER,
    TEST_CHANNEL,
    TEST_SOURCE,
    fetch_item,
    seed_item,
    seed_source,
)


def test_fake_item_travels_through_all_statuses(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory, TEST_SOURCE)
    ai = FakeAIProvider()

    # The item enters the database from a fake source adapter.
    fake_source = FakeSource(
        TEST_SOURCE,
        [
            RawItem(
                url="https://example.test/news/1",
                title="خبر آزمایشی پاکستان",
                text="متن کامل خبر آزمایشی پاکستان برای خلاصه‌سازی.",
                published_at=NOW,
            )
        ],
    )
    fetched = fake_source.fetch_items()
    assert fake_source.fetch_calls == 1
    assert len(fetched) == 1
    raw = fetched[0]
    item = seed_item(
        session_factory,
        url=raw.url,
        title=raw.title,
        body=raw.text,
        published_at=raw.published_at,
    )
    assert item.body_origin == BodyOrigin.FEED
    item_id = item.id

    observed: list[ItemStatus] = [fetch_item(session_factory, item_id).status]
    assert observed == [ItemStatus.NEW]

    # Walk the automatic stages one at a time and record each status.
    steps = [
        (ExtractStage(), ItemStatus.EXTRACTED),
        (DedupeStage(), ItemStatus.DEDUPED),
        (SelectStage(), ItemStatus.SELECTED),
        (WriteStage(), ItemStatus.READY),
        (SubmitStage(), ItemStatus.PENDING_APPROVAL),
    ]
    for stage, expected in steps:
        outcome = run_stage_once(session_factory, stage, ai=ai)
        assert outcome is not None
        assert outcome.error is None
        assert outcome.status == expected
        observed.append(fetch_item(session_factory, item_id).status)

    # Nothing else is due once the item is pending approval.
    assert run_stage_once(session_factory, SubmitStage(), ai=ai) is None
    assert run_automatic_stages(session_factory, ai=ai) == []

    # Human approval: pending_approval -> approved, with a publication placeholder.
    approved = approve_item(
        session_factory, item_id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL
    )
    assert approved.status == ItemStatus.APPROVED
    observed.append(fetch_item(session_factory, item_id).status)
    with session_factory() as session:
        repos = Repositories.for_session(session)
        output = repos.outputs.get_summary_for_item(item_id)
        assert output is not None
        placeholder = repos.publications.get(output.id, TEST_CHANNEL)
        assert placeholder is not None
        assert placeholder.approved_by == TEST_APPROVER
        assert placeholder.message_id is None
        assert placeholder.sent_at is None

    # Publishing: `sending` is persisted before the external publish call.
    sending_observed: list[ItemStatus] = []

    class ObservingPublisher(FakePublisher):
        def publish(self, message: OutgoingMessage) -> PublishReceipt:
            with session_factory() as session:
                stored = Repositories.for_session(session).items.get(item_id)
                assert stored is not None
                sending_observed.append(stored.status)
            return super().publish(message)

    publisher = ObservingPublisher()
    send_outcomes = send_approved(session_factory, publisher, channel=TEST_CHANNEL)
    assert len(send_outcomes) == 1
    assert send_outcomes[0].status == ItemStatus.PUBLISHED
    assert send_outcomes[0].message_id == "fake-1"
    assert sending_observed == [ItemStatus.SENDING]
    observed.append(ItemStatus.SENDING)
    observed.append(fetch_item(session_factory, item_id).status)

    # All nine statuses, in order, each observed on the item.
    assert observed == list(MAIN_FLOW)

    # The published message carries the generated Persian text and the source link.
    assert len(publisher.sent) == 1
    message = publisher.sent[0]
    assert message.channel == TEST_CHANNEL
    assert "https://example.test/news/1" in message.text
    assert "Fake News" in message.text

    with session_factory() as session:
        repos = Repositories.for_session(session)
        output = repos.outputs.get_summary_for_item(item_id)
        assert output is not None
        assert output.kind == OutputKind.SUMMARY
        assert output.language == "fa"
        assert output.model == "fake-model"
        assert output.prompt_version == "fake-summary-v1"
        assert output.title_text in message.text
        assert output.body_text is not None and output.body_text in message.text
        assert output.tokens_in > 0
        assert output.tokens_out > 0

        publication = repos.publications.get(output.id, TEST_CHANNEL)
        assert publication is not None
        assert publication.approved_by == TEST_APPROVER
        assert publication.message_id == "fake-1"
        assert publication.sent_at is not None
        assert publication.sent_at.tzinfo is not None

        stored = session.get(Item, item_id)
        assert stored is not None
        assert stored.status == ItemStatus.PUBLISHED
        assert stored.attempts == 0
        assert stored.next_retry_at is None
        assert stored.last_error is None
        assert stored.fetched_at.tzinfo is not None

    assert len(ai.calls) == 1
    assert ai.calls[0].source_name == TEST_SOURCE.name
    assert ai.calls[0].url == "https://example.test/news/1"


def test_running_the_whole_flow_twice_is_idempotent(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    item = seed_item(session_factory)
    ai = FakeAIProvider()

    first = run_automatic_stages(session_factory, ai=ai)
    assert [outcome.status for outcome in first] == [
        ItemStatus.EXTRACTED,
        ItemStatus.DEDUPED,
        ItemStatus.SELECTED,
        ItemStatus.READY,
        ItemStatus.PENDING_APPROVAL,
    ]
    assert run_automatic_stages(session_factory, ai=ai) == []
    assert len(ai.calls) == 1
    assert fetch_item(session_factory, item.id).status == ItemStatus.PENDING_APPROVAL
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 1
        assert session.scalar(select(func.count()).select_from(Output)) == 1
        assert session.scalar(select(func.count()).select_from(Publication)) == 0

    approve_item(session_factory, item.id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)
    # Double tap: still one publication, still approved, original approver kept.
    again = approve_item(session_factory, item.id, approved_by="someone-else", channel=TEST_CHANNEL)
    assert again.status == ItemStatus.APPROVED
    with session_factory() as session:
        publications = list(session.scalars(select(Publication)))
        assert len(publications) == 1
        assert publications[0].approved_by == TEST_APPROVER

    publisher = FakePublisher()
    first_send = send_approved(session_factory, publisher, channel=TEST_CHANNEL)
    assert [outcome.status for outcome in first_send] == [ItemStatus.PUBLISHED]
    assert send_approved(session_factory, publisher, channel=TEST_CHANNEL) == []
    assert len(publisher.sent) == 1

    # Running everything again after publishing changes nothing.
    assert run_automatic_stages(session_factory, ai=ai) == []
    assert (
        approve_item(
            session_factory, item.id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL
        ).status
        == ItemStatus.PUBLISHED
    )
    assert send_approved(session_factory, publisher, channel=TEST_CHANNEL) == []
    assert len(publisher.sent) == 1
    assert len(ai.calls) == 1
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Item)) == 1
        assert session.scalar(select(func.count()).select_from(Output)) == 1
        assert session.scalar(select(func.count()).select_from(Publication)) == 1
        output = session.scalars(select(Output)).one()
        publication = session.scalars(select(Publication)).one()
        assert publication.message_id == "fake-1"
        assert publication.output_id == output.id


def test_runner_drains_multiple_items_and_headline_only_item(
    session_factory: sessionmaker[Session],
) -> None:
    seed_source(session_factory)
    first = seed_item(session_factory, url="https://example.test/news/1", title="خبر اول پاکستان")
    second = seed_item(
        session_factory,
        url="https://example.test/news/2",
        title="Headline only Pakistan",
        body=None,
    )
    ai = FakeAIProvider()

    outcomes = run_automatic_stages(session_factory, ai=ai)
    assert len(outcomes) == 10  # 5 stages x 2 items
    assert all(outcome.error is None for outcome in outcomes)
    assert fetch_item(session_factory, first.id).status == ItemStatus.PENDING_APPROVAL
    assert fetch_item(session_factory, second.id).status == ItemStatus.PENDING_APPROVAL
    assert len(ai.calls) == 2

    for item_id in (first.id, second.id):
        approve_item(session_factory, item_id, approved_by=TEST_APPROVER, channel=TEST_CHANNEL)
    publisher = FakePublisher()
    sent = send_approved(session_factory, publisher, channel=TEST_CHANNEL)
    assert [outcome.status for outcome in sent] == [
        ItemStatus.PUBLISHED,
        ItemStatus.PUBLISHED,
    ]
    assert [outcome.message_id for outcome in sent] == ["fake-1", "fake-2"]
    assert len(publisher.sent) == 2

    with session_factory() as session:
        repos = Repositories.for_session(session)
        first_output = repos.outputs.get_summary_for_item(first.id)
        second_output = repos.outputs.get_summary_for_item(second.id)
        assert first_output is not None and first_output.body_text is not None
        # Headline-only item: translated headline and link, no summary invented.
        assert second_output is not None
        assert second_output.title_text.endswith("Headline only Pakistan")
        assert second_output.body_text is None
        assert second_output.tokens_out == 0
        assert "خلاصه آزمایشی" not in publisher.sent[1].text
        assert "https://example.test/news/2" in publisher.sent[1].text
