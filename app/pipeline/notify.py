"""Send approval-mode drafts to every approver once per item."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.runtime_config import RuntimeConfig, resolve_item_template
from app.core.statuses import ItemStatus
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.pipeline.stage import describe_error
from app.publishing.base import DraftNotification, DraftNotifier
from app.publishing.templates import format_post_message


@dataclass(frozen=True, slots=True)
class NotificationOutcome:
    item_id: int
    approver_id: str
    message_id: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _PendingDraft:
    item_id: int
    text: str
    missing_approver_ids: tuple[str, ...]


def _normalise_approvers(approver_ids: Sequence[int | str]) -> tuple[str, ...]:
    seen: list[str] = []
    for approver_id in approver_ids:
        text = str(approver_id).strip()
        if text and text not in seen:
            seen.append(text)
    return tuple(seen)


def notify_pending_approvals(
    session_factory: sessionmaker[Session],
    notifier: DraftNotifier,
    *,
    approver_ids: Sequence[int | str],
    now: datetime | None = None,
    logger: logging.Logger | None = None,
    runtime_config: RuntimeConfig | None = None,
) -> list[NotificationOutcome]:
    """Send drafts for `pending_approval` items to approvers without a notification row.

    A row is recorded only after Telegram confirms delivery; failed sends are retried
    on the next cycle. Each item/approver pair is sent at most once after recording.
    """
    log = logger or logging.getLogger(__name__)
    approvers = _normalise_approvers(approver_ids)
    if not approvers:
        return []
    sent_at = now or utcnow()

    pending: list[_PendingDraft] = []
    with session_factory() as session:
        repos = Repositories.for_session(session)
        for item in repos.items.list_by_status(ItemStatus.PENDING_APPROVAL):
            output = repos.outputs.get_summary_for_item(item.id)
            if output is None:
                log.warning(
                    "pending_approval item %d has no summary output; cannot notify approvers",
                    item.id,
                )
                continue
            if item.source is None:
                log.warning(
                    "pending_approval item %d has no source; cannot notify approvers", item.id
                )
                continue
            notified = {
                notification.approver_id
                for notification in repos.approval_notifications.list_for_item(item.id)
            }
            missing = tuple(approver_id for approver_id in approvers if approver_id not in notified)
            if not missing:
                continue
            text = format_post_message(
                title=output.title_text,
                summary=output.body_text,
                source_name=item.source.name,
                url=item.canonical_url,
                event_at=item.published_at or item.fetched_at,
                template=resolve_item_template(repos, item, active_config=runtime_config),
            )
            pending.append(_PendingDraft(item_id=item.id, text=text, missing_approver_ids=missing))

    outcomes: list[NotificationOutcome] = []
    for draft in pending:
        for approver_id in draft.missing_approver_ids:
            try:
                receipt = notifier.send_draft(
                    chat_id=approver_id,
                    draft=DraftNotification(item_id=draft.item_id, text=draft.text),
                )
            except Exception as exc:
                error = describe_error(exc)
                log.warning(
                    "draft notification for item %d to approver %s failed: %s",
                    draft.item_id,
                    approver_id,
                    error,
                )
                outcomes.append(
                    NotificationOutcome(item_id=draft.item_id, approver_id=approver_id, error=error)
                )
                continue
            with session_factory() as session, session.begin():
                repos = Repositories.for_session(session)
                repos.approval_notifications.record(
                    item_id=draft.item_id,
                    approver_id=approver_id,
                    message_id=receipt.message_id,
                    sent_at=sent_at,
                )
            outcomes.append(
                NotificationOutcome(
                    item_id=draft.item_id,
                    approver_id=approver_id,
                    message_id=receipt.message_id,
                )
            )
    return outcomes
