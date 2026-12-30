"""Human approval transitions: pending_approval -> approved or rejected."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.runtime_config import RuntimeConfig, resolve_item_template
from app.core.statuses import ItemStatus
from app.db.models import Item, utcnow
from app.db.repositories import Repositories
from app.publishing.base import DraftNotifier
from app.publishing.templates import (
    APPROVE_ACTION,
    format_decision_text,
    format_post_message,
    parse_approval_callback,
)


class ApprovalError(Exception):
    """The item cannot be approved/rejected in its current state."""


def approve_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    approved_by: str,
    channel: str,
    history_actor: str | None = None,
    at: datetime | None = None,
) -> Item:
    """Move `pending_approval` -> `approved` and create the publication placeholder.

    Safe to run twice for the same channel (double tap): the unique
    (output_id, channel) row means there is still only one publication and the
    item simply stays in its current approved/sending/published status. Approving
    for a different channel is rejected.
    """
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise LookupError(f"item {item_id} not found")
        output = repos.outputs.get_summary_for_item(item.id)
        if item.status == ItemStatus.PENDING_APPROVAL:
            if output is None:
                raise ApprovalError(f"item {item_id} has no summary output to approve")
            timestamp = at or utcnow()
            actor = history_actor or f"user:{approved_by}"
            repos.publications.create_placeholder(
                output_id=output.id, channel=channel, approved_by=approved_by
            )
            repos.items.transition(
                item,
                ItemStatus.APPROVED,
                actor=actor,
                action="approval.approved",
                details={"channel": channel, "approved_by": approved_by},
                at=timestamp,
            )
            repos.audit_log.add(
                actor=actor,
                action="item.approved",
                entity_type="item",
                entity_id=str(item.id),
                old_value={"status": ItemStatus.PENDING_APPROVAL.value},
                new_value={"status": ItemStatus.APPROVED.value},
                details={"channel": channel, "approved_by": approved_by},
                created_at=timestamp,
            )
            return item
        if item.status in (ItemStatus.APPROVED, ItemStatus.SENDING, ItemStatus.PUBLISHED):
            existing = repos.publications.get(output.id, channel) if output is not None else None
            if existing is not None:
                return item
            raise ApprovalError(
                f"item {item_id} is already {item.status.value} for another channel"
            )
        raise ApprovalError(f"item {item_id} is {item.status.value}, not pending_approval")


def reject_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    rejected_by: str,
    reason: str | None = None,
    history_actor: str | None = None,
    at: datetime | None = None,
) -> Item:
    """Move `pending_approval` -> `rejected`. Safe to run twice."""
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise LookupError(f"item {item_id} not found")
        if item.status == ItemStatus.REJECTED:
            return item
        if item.status != ItemStatus.PENDING_APPROVAL:
            raise ApprovalError(f"item {item_id} is {item.status.value}, not pending_approval")
        timestamp = at or utcnow()
        actor = history_actor or f"user:{rejected_by}"
        repos.items.transition(
            item,
            ItemStatus.REJECTED,
            actor=actor,
            action="approval.rejected",
            details={"rejected_by": rejected_by, "reason": reason},
            at=timestamp,
        )
        # Audit note (the publication row records who approved; rejections have no row).
        item.last_error = f"rejected by {rejected_by}" + (f": {reason}" if reason else "")
        session.flush()
        repos.audit_log.add(
            actor=actor,
            action="item.rejected",
            entity_type="item",
            entity_id=str(item.id),
            old_value={"status": ItemStatus.PENDING_APPROVAL.value},
            new_value={"status": ItemStatus.REJECTED.value},
            details={"rejected_by": rejected_by, "reason": reason},
            created_at=timestamp,
        )
        return item


@dataclass(frozen=True, slots=True)
class DecisionOutcome:
    item_id: int | None
    action: str | None
    authorised: bool
    status: ItemStatus | None = None
    error: str | None = None
    answer_text: str = ""


def _decided_message_text(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    approved: bool,
    decided_by: str,
    runtime_config: RuntimeConfig | None = None,
) -> str | None:
    with session_factory() as session:
        repos = Repositories.for_session(session)
        item = repos.items.get(item_id)
        if item is None or item.source is None:
            return None
        output = repos.outputs.get_summary_for_item(item.id)
        if output is None:
            return None
        original = format_post_message(
            title=output.title_text,
            summary=output.body_text,
            source_name=item.source.name,
            url=item.canonical_url,
            event_at=item.published_at or item.fetched_at,
            template=resolve_item_template(repos, item, active_config=runtime_config),
        )
        return format_decision_text(original, approved=approved, decided_by=decided_by)


def handle_approval_callback(
    session_factory: sessionmaker[Session],
    notifier: DraftNotifier,
    *,
    callback_data: str | None,
    user_id: int,
    allowed_user_ids: Collection[int],
    channel: str,
    chat_id: str | int,
    message_id: str | int,
    logger: logging.Logger | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> DecisionOutcome:
    """Authorize and apply an Approve/Reject callback, then update the draft message.

    Only listed user IDs may act. Approve/reject transitions are idempotent, so
    double taps and duplicate callbacks leave one publication row at most. A
    failed Telegram message edit never undoes an already-recorded decision.
    """
    log = logger or logging.getLogger(__name__)
    parsed = parse_approval_callback(callback_data)
    if parsed is None:
        return DecisionOutcome(
            item_id=None,
            action=None,
            authorised=False,
            error="invalid callback data",
            answer_text="درخواست نامعتبر است.",
        )
    action, item_id = parsed
    if user_id not in set(allowed_user_ids):
        log.warning(
            "unauthorized approval callback: user %s tried %s on item %s", user_id, action, item_id
        )
        return DecisionOutcome(
            item_id=item_id,
            action=action,
            authorised=False,
            error="user is not an authorized approver",
            answer_text="شما مجاز به این اقدام نیستید.",
        )

    approved = action == APPROVE_ACTION
    try:
        if approved:
            item = approve_item(session_factory, item_id, approved_by=str(user_id), channel=channel)
        else:
            item = reject_item(session_factory, item_id, rejected_by=str(user_id))
    except (ApprovalError, LookupError) as exc:
        log.warning("approval callback %s for item %d rejected: %s", action, item_id, exc)
        return DecisionOutcome(
            item_id=item_id,
            action=action,
            authorised=True,
            error=str(exc),
            answer_text="این مورد قابل تغییر نیست.",
        )

    try:
        decided_text = _decided_message_text(
            session_factory,
            item_id,
            approved=approved,
            decided_by=str(user_id),
            runtime_config=runtime_config,
        )
        if decided_text is not None:
            notifier.mark_decided(
                chat_id=str(chat_id), message_id=str(message_id), text=decided_text
            )
    except Exception as exc:
        log.warning("could not update draft message for item %d: %s", item_id, exc)

    return DecisionOutcome(
        item_id=item_id,
        action=action,
        authorised=True,
        status=item.status,
        answer_text="✅ تأیید شد." if approved else "❌ رد شد.",
    )
