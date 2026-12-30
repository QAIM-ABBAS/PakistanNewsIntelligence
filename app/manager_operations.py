"""Phase M3 manager operations service: owned queue, approval and sending actions.

Handlers call this shared service layer; they never query the database or apply
business rules themselves. Every state change is validated, audited and recorded
in the item history. Dangerous actions require a single-use confirmation token.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.core.runtime_config import load_runtime_config, resolve_item_template
from app.core.settings import Settings
from app.core.statuses import ItemStatus
from app.db.models import utcnow
from app.db.repositories import Repositories
from app.pipeline.approve import ApprovalError, approve_item, reject_item
from app.pipeline.stage import describe_error
from app.publishing.base import OutgoingMessage, Publisher
from app.publishing.templates import format_post_message

HISTORY_PAGE_SIZE = 8
CONFIRMATION_TTL_SECONDS = 900

CONFIRM_DROP = "item.drop"
CONFIRM_MARK_SENT = "item.mark_sent"
CONFIRM_RESEND = "item.resend"
CONFIRM_ACTIONS: tuple[str, ...] = (CONFIRM_DROP, CONFIRM_MARK_SENT, CONFIRM_RESEND)


class OperationError(Exception):
    """A manager operation cannot run in the item's current state."""


@dataclass(frozen=True, slots=True)
class ItemHistoryEntry:
    id: int
    created_at: datetime
    actor: str
    action: str
    from_status: str | None
    to_status: str | None
    details: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class OutputDetail:
    id: int
    title_text: str
    body_text: str | None
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PublicationDetail:
    id: int
    channel: str
    message_id: str | None
    approved_by: str | None
    sent_at: datetime | None


@dataclass(frozen=True, slots=True)
class ItemDetail:
    item_id: int
    source_id: str
    source_name: str
    canonical_url: str
    title: str
    body_excerpt: str | None
    body_origin: str
    language: str
    status: ItemStatus
    attempts: int
    last_error: str | None
    importance: int | None
    category: str | None
    fetched_at: datetime
    published_at: datetime | None
    config_version_id: int | None
    duplicate_of: int | None
    output: OutputDetail | None
    publications: tuple[PublicationDetail, ...]
    history: tuple[ItemHistoryEntry, ...]
    history_total: int
    history_page: int
    history_total_pages: int
    active_channel: str | None


@dataclass(frozen=True, slots=True)
class OperationResult:
    item_id: int
    action: str
    ok: bool
    message: str
    status: ItemStatus | None = None


@dataclass(frozen=True, slots=True)
class ConfirmationRecord:
    token: str
    action: str
    entity_type: str
    entity_id: str
    actor: str
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None


def _to_confirmation(row: object) -> ConfirmationRecord:
    return ConfirmationRecord(
        token=row.token,  # type: ignore[attr-defined]
        action=row.action,  # type: ignore[attr-defined]
        entity_type=row.entity_type,  # type: ignore[attr-defined]
        entity_id=row.entity_id,  # type: ignore[attr-defined]
        actor=row.actor,  # type: ignore[attr-defined]
        created_at=row.created_at,  # type: ignore[attr-defined]
        expires_at=row.expires_at,  # type: ignore[attr-defined]
        used_at=row.used_at,  # type: ignore[attr-defined]
    )


def _excerpt(body: str | None, limit: int = 1200) -> str | None:
    if body is None:
        return None
    text = body.strip()
    if not text:
        return None
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def collect_item_detail(
    session_factory: sessionmaker[Session],
    base_settings: Settings,
    item_id: int,
    *,
    history_page: int = 0,
    history_page_size: int = HISTORY_PAGE_SIZE,
) -> ItemDetail | None:
    runtime = load_runtime_config(session_factory, base_settings)
    with session_factory() as session:
        repos = Repositories.for_session(session)
        item = repos.items.get(item_id)
        if item is None:
            return None
        source = repos.sources.get(item.source_id)
        output = repos.outputs.get_summary_for_item(item.id)
        publications: tuple[PublicationDetail, ...] = ()
        if output is not None:
            publications = tuple(
                PublicationDetail(
                    id=row.id,
                    channel=row.channel,
                    message_id=row.message_id,
                    approved_by=row.approved_by,
                    sent_at=row.sent_at,
                )
                for row in repos.publications.list_for_output(output.id)
            )
        history_total = repos.item_history.count_for_item(item.id)
        total_pages = max(1, (history_total + history_page_size - 1) // history_page_size)
        safe_page = min(max(0, history_page), total_pages - 1)
        rows = repos.item_history.list_for_item(
            item.id,
            limit=history_page_size,
            offset=safe_page * history_page_size,
        )
        history = tuple(
            ItemHistoryEntry(
                id=row.id,
                created_at=row.created_at,
                actor=row.actor,
                action=row.action,
                from_status=row.from_status.value if row.from_status is not None else None,
                to_status=row.to_status.value if row.to_status is not None else None,
                details=row.details,
            )
            for row in rows
        )
        return ItemDetail(
            item_id=item.id,
            source_id=item.source_id,
            source_name=source.name if source is not None else item.source_id,
            canonical_url=item.canonical_url,
            title=item.title,
            body_excerpt=_excerpt(item.body),
            body_origin=item.body_origin.value,
            language=item.language,
            status=item.status,
            attempts=item.attempts,
            last_error=item.last_error,
            importance=item.importance,
            category=item.category,
            fetched_at=item.fetched_at,
            published_at=item.published_at,
            config_version_id=item.config_version_id,
            duplicate_of=item.duplicate_of,
            output=(
                OutputDetail(
                    id=output.id,
                    title_text=output.title_text,
                    body_text=output.body_text,
                    model=output.model,
                    prompt_version=output.prompt_version,
                    tokens_in=output.tokens_in,
                    tokens_out=output.tokens_out,
                    created_at=output.created_at,
                )
                if output is not None
                else None
            ),
            publications=publications,
            history=history,
            history_total=history_total,
            history_page=safe_page,
            history_total_pages=total_pages,
            active_channel=runtime.settings.telegram_channel_id,
        )


def _infer_retry_status(repos: Repositories, item: object) -> ItemStatus:
    if repos.outputs.get_summary_for_item(item.id) is not None:  # type: ignore[attr-defined]
        return ItemStatus.READY
    if item.importance is not None or item.category is not None:  # type: ignore[attr-defined]
        return ItemStatus.SELECTED
    if item.embedding is not None or item.embedding_tag is not None:  # type: ignore[attr-defined]
        return ItemStatus.DEDUPED
    body = getattr(item, "body", None)
    if isinstance(body, str) and body.strip():
        return ItemStatus.EXTRACTED
    return ItemStatus.NEW


def retry_failed_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    actor: str,
    now: datetime | None = None,
) -> OperationResult:
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise OperationError("Item not found / مورد پیدا نشد.")
        if item.status != ItemStatus.FAILED:
            raise OperationError(
                f"Item is {item.status.value}, not failed / مورد در وضعیت ناموفق نیست."
            )
        output = repos.outputs.get_summary_for_item(item.id)
        if output is not None:
            publications = repos.publications.list_for_output(output.id)
            if any(row.sent_at is not None for row in publications):
                raise OperationError(
                    "Item already has a sent publication / این مورد قبلاً منتشر شده است."
                )
        target = _infer_retry_status(repos, item)
        previous_error = item.last_error
        repos.items.transition(
            item,
            target,
            actor=actor,
            action="item.retried",
            details={"previous_error": previous_error, "retry_status": target.value},
            at=timestamp,
        )
        repos.audit_log.add(
            actor=actor,
            action="item.retried",
            entity_type="item",
            entity_id=str(item.id),
            old_value={"status": ItemStatus.FAILED.value, "last_error": previous_error},
            new_value={"status": target.value},
            created_at=timestamp,
        )
        return OperationResult(
            item_id=item.id,
            action="retry",
            ok=True,
            message=f"Retried from {target.value} / تلاش مجدد شد.",
            status=target,
        )


def drop_failed_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    actor: str,
    reason: str | None = None,
    now: datetime | None = None,
) -> OperationResult:
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise OperationError("Item not found / مورد پیدا نشد.")
        if item.status != ItemStatus.FAILED:
            raise OperationError(
                f"Item is {item.status.value}, not failed / مورد در وضعیت ناموفق نیست."
            )
        previous_error = item.last_error
        repos.items.transition(
            item,
            ItemStatus.REJECTED,
            actor=actor,
            action="item.dropped",
            details={"reason": reason or "", "previous_error": previous_error},
            at=timestamp,
        )
        repos.audit_log.add(
            actor=actor,
            action="item.dropped",
            entity_type="item",
            entity_id=str(item.id),
            old_value={"status": ItemStatus.FAILED.value, "last_error": previous_error},
            new_value={"status": ItemStatus.REJECTED.value},
            details={"reason": reason or ""},
            created_at=timestamp,
        )
        return OperationResult(
            item_id=item.id,
            action="drop",
            ok=True,
            message="Dropped / از صف حذف شد.",
            status=ItemStatus.REJECTED,
        )


def approve_draft(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    actor: str,
    user_id: int,
    base_settings: Settings,
    now: datetime | None = None,
) -> OperationResult:
    runtime = load_runtime_config(session_factory, base_settings)
    channel = runtime.settings.telegram_channel_id
    if not channel:
        raise OperationError("TELEGRAM_CHANNEL_ID is missing / کانال تنظیم نشده است.")
    try:
        item = approve_item(
            session_factory,
            item_id,
            approved_by=str(user_id),
            channel=channel,
            history_actor=actor,
            at=now,
        )
    except (ApprovalError, LookupError) as exc:
        return OperationResult(
            item_id=item_id,
            action="approve",
            ok=False,
            message=f"{exc} / این مورد قابل تأیید نیست.",
        )
    return OperationResult(
        item_id=item_id,
        action="approve",
        ok=True,
        message="Approved / تأیید شد.",
        status=item.status,
    )


def reject_draft(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    actor: str,
    user_id: int,
    reason: str | None = None,
    now: datetime | None = None,
) -> OperationResult:
    try:
        item = reject_item(
            session_factory,
            item_id,
            rejected_by=str(user_id),
            reason=reason,
            history_actor=actor,
            at=now,
        )
    except (ApprovalError, LookupError) as exc:
        return OperationResult(
            item_id=item_id,
            action="reject",
            ok=False,
            message=f"{exc} / این مورد قابل رد نیست.",
        )
    return OperationResult(
        item_id=item_id,
        action="reject",
        ok=True,
        message="Rejected / رد شد.",
        status=item.status,
    )


def _validate_sending_state(
    repos: Repositories,
    item: object,
    *,
    require_unsent_publication: bool = True,
) -> tuple[object | None, object | None]:
    if item.status != ItemStatus.SENDING:  # type: ignore[attr-defined]
        raise OperationError(
            f"Item is {item.status.value}, not sending / مورد در حال ارسال نیست."  # type: ignore[attr-defined]
        )
    output = repos.outputs.get_summary_for_item(item.id)  # type: ignore[attr-defined]
    if output is None:
        raise OperationError("Item has no summary output / خروجی خلاصه وجود ندارد.")
    publications = repos.publications.list_for_output(output.id)
    if any(row.sent_at is not None for row in publications):
        raise OperationError("Item already has a sent publication / این مورد قبلاً منتشر شده است.")
    unsent = [row for row in publications if row.sent_at is None]
    if require_unsent_publication and len(unsent) != 1:
        raise OperationError(
            "Sending item needs exactly one unsent publication / انتشار در انتظار ارسال نیست."
        )
    return output, unsent[0] if unsent else None


def prepare_item_confirmation(
    session_factory: sessionmaker[Session],
    item_id: int,
    action: str,
    *,
    actor: str,
    base_settings: Settings,
    now: datetime | None = None,
) -> ConfirmationRecord:
    """Validate the action state and create a single-use confirmation token."""
    if action not in CONFIRM_ACTIONS:
        raise OperationError("Unknown confirmation action / عملیات نامعتبر است.")
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise OperationError("Item not found / مورد پیدا نشد.")
        if action == CONFIRM_DROP:
            if item.status != ItemStatus.FAILED:
                raise OperationError(
                    f"Item is {item.status.value}, not failed / مورد در وضعیت ناموفق نیست."
                )
        else:
            _validate_sending_state(repos, item)
            publication = repos.publications.list_for_output(
                repos.outputs.get_summary_for_item(item.id).id  # type: ignore[union-attr]
            )[0]
            if publication.message_id is not None:
                raise OperationError(
                    "Publication already has a message id / انتشار شناسه پیام دارد."
                )
            if action == CONFIRM_RESEND and not base_settings.telegram_bot_token:
                raise OperationError("TELEGRAM_BOT_TOKEN is missing / توکن ربات تنظیم نشده است.")
        token = secrets.token_hex(8)
        while repos.manager_confirmations.get(token) is not None:
            token = secrets.token_hex(8)
        # Only the newest confirmation for this action/entity may remain usable.
        repos.manager_confirmations.invalidate_unused(
            entity_type="item",
            entity_id=str(item_id),
            action=action,
            at=timestamp,
        )
        row = repos.manager_confirmations.create(
            token=token,
            action=action,
            entity_type="item",
            entity_id=str(item_id),
            actor=actor,
            created_at=timestamp,
            expires_at=timestamp + timedelta(seconds=CONFIRMATION_TTL_SECONDS),
        )
        return _to_confirmation(row)


def _claim_confirmation(
    session_factory: sessionmaker[Session],
    token: str,
    *,
    actor: str,
    now: datetime,
    action: str | None = None,
    entity_id: int | str | None = None,
) -> ConfirmationRecord:
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        row = repos.manager_confirmations.get_for_update(token)
        if row is None:
            raise OperationError("Confirmation not found / تأییدیه پیدا نشد.")
        if row.actor != actor:
            raise OperationError(
                "Confirmation belongs to another user / تأییدیه متعلق به کاربر دیگری است."
            )
        if action is not None and row.action != action:
            raise OperationError(
                "Confirmation does not match action / تأییدیه با عملیات مطابقت ندارد."
            )
        if entity_id is not None and row.entity_id != str(entity_id):
            raise OperationError(
                "Confirmation does not match action / تأییدیه با عملیات مطابقت ندارد."
            )
        if row.used_at is not None:
            raise OperationError("Confirmation already used / این تأییدیه قبلاً استفاده شده است.")
        if row.expires_at <= now:
            raise OperationError("Confirmation expired / این تأییدیه منقضی شده است.")
        repos.manager_confirmations.mark_used(row, at=now)
        return _to_confirmation(row)


def claim_confirmation(
    session_factory: sessionmaker[Session],
    token: str,
    *,
    actor: str,
    now: datetime | None = None,
) -> ConfirmationRecord:
    """Lock and single-use claim a confirmation token for its owning actor."""
    return _claim_confirmation(session_factory, token, actor=actor, now=now or utcnow())


def consume_confirmation(
    session_factory: sessionmaker[Session],
    token: str,
    *,
    actor: str,
    action: str,
    entity_id: int | str,
    now: datetime | None = None,
) -> ConfirmationRecord:
    return _claim_confirmation(
        session_factory,
        token,
        actor=actor,
        now=now or utcnow(),
        action=action,
        entity_id=entity_id,
    )


def cancel_confirmation(
    session_factory: sessionmaker[Session],
    token: str,
    *,
    actor: str,
    now: datetime | None = None,
) -> ConfirmationRecord:
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        row = repos.manager_confirmations.get_for_update(token)
        if row is None:
            raise OperationError("Confirmation not found / تأییدیه پیدا نشد.")
        if row.actor != actor:
            raise OperationError(
                "Confirmation belongs to another user / تأییدیه متعلق به کاربر دیگری است."
            )
        if row.used_at is None:
            repos.manager_confirmations.mark_used(row, at=timestamp)
        return _to_confirmation(row)


def mark_sending_sent(
    session_factory: sessionmaker[Session],
    item_id: int,
    *,
    actor: str,
    now: datetime | None = None,
) -> OperationResult:
    timestamp = now or utcnow()
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise OperationError("Item not found / مورد پیدا نشد.")
        output, publication = _validate_sending_state(repos, item)
        assert output is not None and publication is not None
        repos.publications.mark_sent(
            publication,
            message_id=publication.message_id,
            sent_at=timestamp,
        )
        repos.items.transition(
            item,
            ItemStatus.PUBLISHED,
            actor=actor,
            action="item.marked_sent",
            details={"channel": publication.channel, "message_id": publication.message_id},
            at=timestamp,
        )
        repos.audit_log.add(
            actor=actor,
            action="item.marked_sent",
            entity_type="item",
            entity_id=str(item.id),
            old_value={"status": ItemStatus.SENDING.value},
            new_value={"status": ItemStatus.PUBLISHED.value},
            details={"channel": publication.channel, "manual": True},
            created_at=timestamp,
        )
        return OperationResult(
            item_id=item.id,
            action="mark_sent",
            ok=True,
            message="Marked sent / به‌عنوان ارسال‌شده ثبت شد.",
            status=ItemStatus.PUBLISHED,
        )


def resend_sending_item(
    session_factory: sessionmaker[Session],
    item_id: int,
    publisher: Publisher | None,
    *,
    actor: str,
    base_settings: Settings,
    now: datetime | None = None,
) -> OperationResult:
    if publisher is None:
        raise OperationError(
            "TELEGRAM_BOT_TOKEN is missing; resend unavailable / ارسال مجدد ممکن نیست."
        )
    timestamp = now or utcnow()
    runtime = load_runtime_config(session_factory, base_settings)
    # Hold the item row lock across the external publish call so two concurrent
    # resend attempts can never both publish: the second sees PUBLISHED/sent.
    with session_factory() as session, session.begin():
        repos = Repositories.for_session(session)
        item = repos.items.claim_for_update(item_id)
        if item is None:
            raise OperationError("Item not found / مورد پیدا نشد.")
        output, publication = _validate_sending_state(repos, item)
        assert output is not None and publication is not None
        if publication.message_id is not None:
            raise OperationError("Publication already has a message id / انتشار شناسه پیام دارد.")
        source = repos.sources.get(item.source_id)
        if source is None:
            raise OperationError("Item source not found / منبع مورد پیدا نشد.")
        template = resolve_item_template(repos, item, active_config=runtime)
        message = OutgoingMessage(
            channel=publication.channel,
            text=format_post_message(
                title=output.title_text,
                summary=output.body_text,
                source_name=source.name,
                url=item.canonical_url,
                event_at=item.published_at or item.fetched_at,
                template=template,
            ),
        )
        try:
            receipt = publisher.publish(message)
        except Exception as exc:
            error = describe_error(exc)
            repos.items.record_sending_error(item, error, actor=actor, at=timestamp)
            repos.audit_log.add(
                actor=actor,
                action="item.resend_failed",
                entity_type="item",
                entity_id=str(item.id),
                old_value={"status": ItemStatus.SENDING.value},
                new_value={"status": ItemStatus.SENDING.value},
                details={"channel": publication.channel, "error": error},
                created_at=timestamp,
            )
            return OperationResult(
                item_id=item.id,
                action="resend",
                ok=False,
                message=f"Resend failed, still sending / ارسال مجدد ناموفق بود: {error}",
                status=ItemStatus.SENDING,
            )
        repos.publications.mark_sent(
            publication,
            message_id=receipt.message_id,
            sent_at=timestamp,
        )
        repos.items.transition(
            item,
            ItemStatus.PUBLISHED,
            actor=actor,
            action="item.resent",
            details={"channel": publication.channel, "message_id": receipt.message_id},
            at=timestamp,
        )
        repos.audit_log.add(
            actor=actor,
            action="item.resent",
            entity_type="item",
            entity_id=str(item.id),
            old_value={"status": ItemStatus.SENDING.value},
            new_value={"status": ItemStatus.PUBLISHED.value},
            details={"channel": publication.channel, "message_id": receipt.message_id},
            created_at=timestamp,
        )
        return OperationResult(
            item_id=item.id,
            action="resend",
            ok=True,
            message="Resent and published / ارسال مجدد انجام شد.",
            status=ItemStatus.PUBLISHED,
        )
