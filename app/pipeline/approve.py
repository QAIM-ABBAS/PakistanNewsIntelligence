"""Human approval transitions: pending_approval -> approved or rejected."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from app.core.statuses import ItemStatus
from app.db.models import Item
from app.db.repositories import Repositories


class ApprovalError(Exception):
    """The item cannot be approved/rejected in its current state."""


def approve_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    approved_by: str,
    channel: str,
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
            repos.publications.create_placeholder(
                output_id=output.id, channel=channel, approved_by=approved_by
            )
            repos.items.transition(item, ItemStatus.APPROVED)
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
        repos.items.transition(item, ItemStatus.REJECTED)
        # Audit note until Phase 6 adds a dedicated approval/rejection record.
        item.last_error = f"rejected by {rejected_by}" + (f": {reason}" if reason else "")
        session.flush()
        return item
