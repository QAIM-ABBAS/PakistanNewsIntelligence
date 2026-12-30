"""Stage approved -> sending -> published through the Publisher interface.

`sending` is committed before the external publish call. If the publish call
fails or the process crashes, the item stays in `sending` flagged for a human
and is never resent automatically (the post may already be live).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.runtime_config import RuntimeConfig, resolve_item_template
from app.core.statuses import ItemStatus
from app.db.models import Item, Output, utcnow
from app.db.repositories import Repositories
from app.pipeline.stage import describe_error
from app.publishing.base import OutgoingMessage, Publisher
from app.publishing.templates import format_post_message


@dataclass(frozen=True, slots=True)
class SendOutcome:
    item_id: int
    status: ItemStatus
    message_id: str | None = None
    error: str | None = None


def _message_text(
    output: Output,
    item: Item,
    source_name: str,
    template: Mapping[str, str] | None = None,
) -> str:
    return format_post_message(
        title=output.title_text,
        summary=output.body_text,
        source_name=source_name,
        url=item.canonical_url,
        event_at=item.published_at or item.fetched_at,
        template=template,
    )


def send_one_approved(
    session_factory: sessionmaker[Session],
    publisher: Publisher,
    *,
    channel: str,
    now: datetime | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> SendOutcome | None:
    """Send the next `approved` item to `channel`. Returns None when none is due."""
    claim_now = now or utcnow()

    # Phase 1: lock the approved item, verify its approval for this channel and
    # durably mark it `sending` before any external call.
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_next_for_update(ItemStatus.APPROVED, now=claim_now)
        if item is None:
            return None
        item_id = item.id
        output = repos.outputs.get_summary_for_item(item_id)
        if output is None:
            error = f"approved item {item_id} has no summary output"
            repos.items.record_failure(item, error, now=claim_now, permanent=True)
            return SendOutcome(item_id=item_id, status=item.status, error=error)
        publication = repos.publications.get(output.id, channel)
        if publication is None:
            error = f"approved item {item_id} has no approval for channel {channel!r}"
            repos.items.record_failure(item, error, now=claim_now, permanent=True)
            return SendOutcome(item_id=item_id, status=item.status, error=error)
        source_name = item.source.name
        template = resolve_item_template(repos, item, active_config=runtime_config)
        message = OutgoingMessage(
            channel=channel,
            text=_message_text(output, item, source_name, template),
        )
        repos.items.transition(
            item,
            ItemStatus.SENDING,
            actor="bot",
            action="send.started",
            details={"channel": channel, "publication_id": publication.id},
            at=claim_now,
        )
        publication_id = publication.id

    # Phase 2: external publish, outside any database transaction.
    try:
        receipt = publisher.publish(message)
    except Exception as exc:
        error = describe_error(exc)
        with session_factory() as session, session.begin():
            repos = Repositories.for_session(session)
            item = repos.items.get(item_id)
            if item is None:
                raise LookupError(f"item {item_id} disappeared during publish") from exc
            repos.items.record_sending_error(item, error, actor="bot", at=claim_now)
            stuck_status = item.status
        return SendOutcome(item_id=item_id, status=stuck_status, error=error)

    # Phase 3: record the receipt and finish. A crash before this commit leaves
    # the item in `sending` for a human; it is never resent automatically.
    sent_at = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.get(item_id)
        publication = repos.publications.get_by_id(publication_id)
        if item is None or publication is None:
            raise LookupError(
                f"item {item_id} or publication {publication_id} disappeared during publish"
            )
        repos.publications.mark_sent(publication, message_id=receipt.message_id, sent_at=sent_at)
        repos.items.transition(
            item,
            ItemStatus.PUBLISHED,
            actor="bot",
            action="send.published",
            details={"channel": publication.channel, "message_id": receipt.message_id},
            at=sent_at,
        )
        final_status = item.status
    return SendOutcome(item_id=item_id, status=final_status, message_id=receipt.message_id)


def send_approved(
    session_factory: sessionmaker[Session],
    publisher: Publisher,
    *,
    channel: str,
    now: datetime | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> list[SendOutcome]:
    """Drain all `approved` items for `channel`. Items in `sending` are never touched."""
    outcomes: list[SendOutcome] = []
    while True:
        outcome = send_one_approved(
            session_factory,
            publisher,
            channel=channel,
            now=now,
            runtime_config=runtime_config,
        )
        if outcome is None:
            break
        outcomes.append(outcome)
    return outcomes


def stuck_sending_item_ids(session_factory: sessionmaker[Session]) -> list[int]:
    """Items left in `sending` after a crash or publish error (need human review)."""
    with session_factory() as session:
        repos = Repositories.for_session(session)
        return [item.id for item in repos.items.stuck_in_sending()]
