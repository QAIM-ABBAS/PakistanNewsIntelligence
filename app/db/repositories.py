"""Repositories: the only place that reads or writes domain tables."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.statuses import (
    MAX_ATTEMPTS,
    BodyOrigin,
    ItemStatus,
    OutputKind,
    backoff_delay,
)
from app.db.models import (
    Admin,
    AlertState,
    ApprovalNotification,
    AuditLog,
    ConfigVersion,
    GoogleNewsLink,
    Item,
    ItemHistory,
    ManagerConfirmation,
    Output,
    PipelineControl,
    ProcessHeartbeat,
    PromptVersion,
    Publication,
    Setting,
    Source,
    utcnow,
)

ACTIVE_QUEUE_STATUSES: tuple[ItemStatus, ...] = (
    ItemStatus.NEW,
    ItemStatus.EXTRACTED,
    ItemStatus.DEDUPED,
    ItemStatus.SELECTED,
    ItemStatus.READY,
    ItemStatus.PENDING_APPROVAL,
    ItemStatus.APPROVED,
)

MAX_ERROR_LENGTH = 4000


def _short_error(error: str) -> str:
    text = error.strip() or "unknown error"
    if len(text) > MAX_ERROR_LENGTH:
        return text[: MAX_ERROR_LENGTH - 3] + "..."
    return text


class SourceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        id: str,
        name: str,
        type: str,
        url: str,
        language: str,
        enabled: bool = True,
        fetch_interval: int = 300,
        fetch_pages: bool = True,
    ) -> Source:
        source = Source(
            id=id,
            name=name,
            type=type,
            url=url,
            language=language,
            enabled=enabled,
            fetch_interval=fetch_interval,
            fetch_pages=fetch_pages,
        )
        self.session.add(source)
        self.session.flush()
        return source

    def upsert(
        self,
        *,
        id: str,
        name: str,
        type: str,
        url: str,
        language: str,
        enabled: bool = True,
        fetch_interval: int = 300,
        fetch_pages: bool = True,
    ) -> Source:
        """Create the source row or refresh its settings from config."""
        source = self.get(id)
        if source is None:
            return self.create(
                id=id,
                name=name,
                type=type,
                url=url,
                language=language,
                enabled=enabled,
                fetch_interval=fetch_interval,
                fetch_pages=fetch_pages,
            )
        source.name = name
        source.type = type
        source.url = url
        source.language = language
        source.enabled = enabled
        source.fetch_interval = fetch_interval
        source.fetch_pages = fetch_pages
        self.session.flush()
        return source

    def mark_success(self, source_id: str, *, at: datetime) -> Source:
        source = self.get(source_id)
        if source is None:
            raise LookupError(f"source {source_id!r} not found")
        source.last_success_at = at
        source.last_error = None
        self.session.flush()
        return source

    def mark_error(self, source_id: str, error: str) -> Source:
        source = self.get(source_id)
        if source is None:
            raise LookupError(f"source {source_id!r} not found")
        source.last_error = _short_error(error)
        self.session.flush()
        return source

    def get(self, source_id: str) -> Source | None:
        return self.session.get(Source, source_id)

    def list_all(self) -> list[Source]:
        return list(self.session.scalars(select(Source).order_by(Source.id)))

    def list_enabled(self) -> list[Source]:
        stmt = select(Source).where(Source.enabled.is_(True)).order_by(Source.id)
        return list(self.session.scalars(stmt))


class ItemRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _add_history(
        self,
        item_id: int,
        *,
        actor: str,
        action: str,
        from_status: ItemStatus | None,
        to_status: ItemStatus | None,
        details: dict[str, object] | None = None,
        at: datetime | None = None,
    ) -> ItemHistory:
        row = ItemHistory(
            item_id=item_id,
            created_at=at or utcnow(),
            actor=actor,
            action=action,
            from_status=from_status,
            to_status=to_status,
            details=details,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def add_history(
        self,
        item_id: int,
        *,
        actor: str,
        action: str,
        from_status: ItemStatus | None = None,
        to_status: ItemStatus | None = None,
        details: dict[str, object] | None = None,
        at: datetime | None = None,
    ) -> ItemHistory:
        return self._add_history(
            item_id,
            actor=actor,
            action=action,
            from_status=from_status,
            to_status=to_status,
            details=details,
            at=at,
        )

    def create(
        self,
        *,
        source_id: str,
        canonical_url: str,
        title: str,
        language: str,
        body: str | None = None,
        body_origin: BodyOrigin = BodyOrigin.NONE,
        published_at: datetime | None = None,
        fetched_at: datetime | None = None,
        status: ItemStatus = ItemStatus.NEW,
        importance: int | None = None,
        category: str | None = None,
        embedding: Sequence[float] | None = None,
        embedding_tag: str | None = None,
        config_version_id: int | None = None,
    ) -> Item:
        item = Item(
            source_id=source_id,
            canonical_url=canonical_url,
            title=title,
            body=body,
            body_origin=body_origin,
            language=language,
            published_at=published_at,
            fetched_at=fetched_at or utcnow(),
            status=status,
            importance=importance,
            category=category,
            embedding=list(embedding) if embedding is not None else None,
            embedding_tag=embedding_tag,
            config_version_id=config_version_id,
        )
        self.session.add(item)
        self.session.flush()
        self._add_history(
            item.id,
            actor="system",
            action="item.created",
            from_status=None,
            to_status=status,
            details={"source_id": source_id, "url": canonical_url},
        )
        return item

    def get(self, item_id: int) -> Item | None:
        return self.session.get(Item, item_id)

    def insert_if_new(
        self,
        *,
        source_id: str,
        canonical_url: str,
        title: str,
        language: str,
        body: str | None = None,
        body_origin: BodyOrigin = BodyOrigin.NONE,
        published_at: datetime | None = None,
        fetched_at: datetime | None = None,
        config_version_id: int | None = None,
    ) -> tuple[Item, bool]:
        """Insert a NEW item unless its canonical_url already exists.

        Uses INSERT ... ON CONFLICT DO NOTHING so concurrent collectors cannot
        create duplicate rows or raise a race error. Returns (item, created).
        """
        stmt = (
            pg_insert(Item)
            .values(
                source_id=source_id,
                canonical_url=canonical_url,
                title=title,
                body=body,
                body_origin=body_origin,
                language=language,
                published_at=published_at,
                fetched_at=fetched_at or utcnow(),
                status=ItemStatus.NEW,
                attempts=0,
                config_version_id=config_version_id,
            )
            .on_conflict_do_nothing(constraint="uq_items_canonical_url")
            .returning(Item.id)
        )
        new_id = self.session.scalar(stmt)
        if new_id is None:
            existing = self.get_by_url(canonical_url)
            if existing is None:
                raise RuntimeError(f"conflict on {canonical_url!r} but no existing item found")
            return existing, False
        item = self.get(new_id)
        if item is None:
            raise RuntimeError(f"inserted item {new_id} could not be reloaded")
        self._add_history(
            item.id,
            actor="fetcher",
            action="item.created",
            from_status=None,
            to_status=ItemStatus.NEW,
            details={"source_id": source_id, "url": canonical_url},
            at=fetched_at or utcnow(),
        )
        return item, True

    def set_body(self, item: Item, *, body: str | None, origin: BodyOrigin) -> Item:
        """Record extracted article text and where it came from."""
        item.body = body
        item.body_origin = origin
        self.session.flush()
        return item

    def set_embedding(self, item: Item, embedding: Sequence[float], *, embedding_tag: str) -> Item:
        cleaned_tag = embedding_tag.strip()
        if not cleaned_tag:
            raise ValueError("embedding_tag must not be empty")
        item.embedding = [float(value) for value in embedding]
        item.embedding_tag = cleaned_tag
        self.session.flush()
        return item

    def set_score(self, item: Item, *, importance: int, category: str | None) -> Item:
        """Store validated AI relevance results (importance and category)."""
        item.importance = importance
        item.category = category
        self.session.flush()
        return item

    def mark_duplicate(
        self,
        item: Item,
        *,
        original_id: int,
        actor: str = "system",
        at: datetime | None = None,
    ) -> Item:
        """Move `item` to the side state `duplicate`, pointing at the original."""
        item.duplicate_of = original_id
        return self.transition(
            item,
            ItemStatus.DUPLICATE,
            actor=actor,
            action="item.duplicate",
            details={"duplicate_of": original_id},
            at=at,
        )

    def list_recent_originals(self, *, window_start: datetime, before_id: int) -> list[Item]:
        """Earlier non-duplicate items fetched since `window_start` (candidates for dedupe).

        `before_id` keeps matches pointing to an earlier original only, so items
        claimed in id order can never form duplicate chains or cycles.
        """
        stmt = (
            select(Item)
            .where(
                Item.id < before_id,
                Item.fetched_at >= window_start,
                Item.duplicate_of.is_(None),
                Item.status != ItemStatus.FAILED,
            )
            .order_by(Item.id)
        )
        return list(self.session.scalars(stmt))

    def get_by_url(self, canonical_url: str) -> Item | None:
        stmt = select(Item).where(Item.canonical_url == canonical_url)
        return self.session.scalars(stmt).first()

    def list_by_status(self, status: ItemStatus) -> list[Item]:
        stmt = select(Item).where(Item.status == status).order_by(Item.id)
        return list(self.session.scalars(stmt))

    def list_by_status_page(self, status: ItemStatus, *, limit: int, offset: int = 0) -> list[Item]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        stmt = (
            select(Item).where(Item.status == status).order_by(Item.id).limit(limit).offset(offset)
        )
        return list(self.session.scalars(stmt))

    def stuck_in_sending(self) -> list[Item]:
        """Items left in `sending` (crash or publish error): need a human, never auto-resend."""
        return self.list_by_status(ItemStatus.SENDING)

    def list_failed_since(self, *, since: datetime) -> list[Item]:
        """Failed items fetched at or after `since` (newest first)."""
        stmt = (
            select(Item)
            .where(Item.status == ItemStatus.FAILED, Item.fetched_at >= since)
            .order_by(Item.id.desc())
        )
        return list(self.session.scalars(stmt))

    def count_by_status(self) -> dict[ItemStatus, int]:
        """Count all items grouped by status (missing statuses are omitted)."""
        stmt = select(Item.status, func.count(Item.id)).group_by(Item.status)
        return {status: int(count) for status, count in self.session.execute(stmt)}

    def list_recent_failures(self, limit: int = 50) -> list[Item]:
        """Items currently failed or carrying an error, newest first."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        stmt = (
            select(Item)
            .where(or_(Item.status == ItemStatus.FAILED, Item.last_error.is_not(None)))
            .order_by(Item.fetched_at.desc(), Item.id.desc())
            .limit(limit)
        )
        return list(self.session.scalars(stmt))

    def active_queue_stats(self) -> tuple[int, datetime | None]:
        """Count and oldest fetched_at of items waiting in the active pipeline queue."""
        stmt = select(func.count(Item.id), func.min(Item.fetched_at)).where(
            Item.status.in_(ACTIVE_QUEUE_STATUSES)
        )
        count, oldest = self.session.execute(stmt).one()
        return int(count), oldest

    def claim_next_for_update(
        self, status: ItemStatus, *, now: datetime | None = None
    ) -> Item | None:
        """Lock and return the next due item in `status` using FOR UPDATE SKIP LOCKED.

        The caller must keep the transaction open while working on the item and
        commit the transition, otherwise another worker could claim it too.
        """
        effective_now = now or utcnow()
        stmt = (
            select(Item)
            .where(
                Item.status == status,
                or_(Item.next_retry_at.is_(None), Item.next_retry_at <= effective_now),
            )
            .order_by(Item.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return self.session.scalars(stmt).first()

    def claim_for_update(self, item_id: int) -> Item | None:
        stmt = select(Item).where(Item.id == item_id).with_for_update()
        return self.session.scalars(stmt).first()

    def transition(
        self,
        item: Item,
        status: ItemStatus,
        *,
        actor: str = "system",
        action: str = "status.changed",
        details: dict[str, object] | None = None,
        at: datetime | None = None,
    ) -> Item:
        """Move an item to a new status. A successful move resets retry counters."""
        previous = item.status
        item.status = status
        item.attempts = 0
        item.next_retry_at = None
        item.last_error = None
        self.session.flush()
        if previous != status:
            self._add_history(
                item.id,
                actor=actor,
                action=action,
                from_status=previous,
                to_status=status,
                details=details,
                at=at,
            )
        return item

    def record_failure(
        self,
        item: Item,
        error: str,
        *,
        now: datetime | None = None,
        permanent: bool = False,
        max_attempts: int = MAX_ATTEMPTS,
        actor: str = "system",
    ) -> Item:
        """Apply the retry rule: keep status + backoff, or FAILED after max attempts."""
        effective_now = now or utcnow()
        previous = item.status
        item.attempts += 1
        item.last_error = _short_error(error)
        if permanent or item.attempts >= max_attempts:
            item.status = ItemStatus.FAILED
            item.next_retry_at = None
        else:
            item.next_retry_at = effective_now + backoff_delay(item.attempts)
        self.session.flush()
        self._add_history(
            item.id,
            actor=actor,
            action="item.failed" if item.status == ItemStatus.FAILED else "item.retry_scheduled",
            from_status=previous,
            to_status=item.status,
            details={
                "error": _short_error(error),
                "attempts": item.attempts,
                "permanent": permanent,
            },
            at=effective_now,
        )
        return item

    def defer(
        self,
        item: Item,
        *,
        until: datetime,
        reason: str,
        actor: str = "system",
        at: datetime | None = None,
    ) -> Item:
        """Keep the current status and retry after `until` without spending an attempt."""
        item.next_retry_at = until
        item.last_error = _short_error(reason)
        self.session.flush()
        self._add_history(
            item.id,
            actor=actor,
            action="item.deferred",
            from_status=item.status,
            to_status=item.status,
            details={"until": until.isoformat(), "reason": _short_error(reason)},
            at=at,
        )
        return item

    def record_sending_error(
        self,
        item: Item,
        error: str,
        *,
        actor: str = "system",
        at: datetime | None = None,
    ) -> Item:
        """Keep a failed publish in `sending` for a human; never schedule an auto-retry.

        The post may already be live even though the publisher raised, so the
        item stays flagged in `sending` and is never resent automatically.
        """
        item.attempts += 1
        item.last_error = _short_error(error)
        item.next_retry_at = None
        self.session.flush()
        self._add_history(
            item.id,
            actor=actor,
            action="item.send_failed",
            from_status=item.status,
            to_status=item.status,
            details={"error": _short_error(error), "attempts": item.attempts},
            at=at,
        )
        return item


class GoogleNewsLinkRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, google_url: str) -> GoogleNewsLink | None:
        return self.session.get(GoogleNewsLink, google_url)

    def record(
        self,
        *,
        google_url: str,
        decoded_url: str | None,
        error: str | None,
        checked_at: datetime,
    ) -> None:
        """Insert one attempt; concurrent or repeated attempts never overwrite it."""
        stmt = (
            pg_insert(GoogleNewsLink)
            .values(
                google_url=google_url,
                decoded_url=decoded_url,
                error=_short_error(error) if error else None,
                checked_at=checked_at,
            )
            .on_conflict_do_nothing(index_elements=[GoogleNewsLink.google_url])
        )
        self.session.execute(stmt)
        self.session.flush()


class OutputRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        item_id: int,
        title_text: str,
        body_text: str | None,
        model: str,
        prompt_version: str,
        kind: OutputKind = OutputKind.SUMMARY,
        language: str = "fa",
        tokens_in: int = 0,
        tokens_out: int = 0,
        created_at: datetime | None = None,
    ) -> Output:
        output = Output(
            item_id=item_id,
            kind=kind,
            language=language,
            title_text=title_text,
            body_text=body_text,
            model=model,
            prompt_version=prompt_version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            created_at=created_at or utcnow(),
        )
        self.session.add(output)
        self.session.flush()
        return output

    def token_totals_between(self, *, start: datetime, end: datetime) -> tuple[int, int]:
        """Total input/output tokens recorded on outputs created in [start, end)."""
        stmt = select(
            func.coalesce(func.sum(Output.tokens_in), 0),
            func.coalesce(func.sum(Output.tokens_out), 0),
        ).where(Output.created_at >= start, Output.created_at < end)
        tokens_in, tokens_out = self.session.execute(stmt).one()
        return int(tokens_in), int(tokens_out)

    def get_summary_for_item(
        self,
        item_id: int,
        *,
        language: str = "fa",
        kind: OutputKind = OutputKind.SUMMARY,
    ) -> Output | None:
        """Return the item's summary output (MVP output language is Persian)."""
        stmt = select(Output).where(
            Output.item_id == item_id,
            Output.kind == kind,
            Output.language == language,
        )
        return self.session.scalars(stmt).first()

    def get_by_id(self, output_id: int) -> Output | None:
        return self.session.get(Output, output_id)


class PublicationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, output_id: int, channel: str) -> Publication | None:
        stmt = select(Publication).where(
            Publication.output_id == output_id, Publication.channel == channel
        )
        return self.session.scalars(stmt).first()

    def get_by_id(self, publication_id: int) -> Publication | None:
        return self.session.get(Publication, publication_id)

    def list_for_output(self, output_id: int) -> list[Publication]:
        stmt = (
            select(Publication).where(Publication.output_id == output_id).order_by(Publication.id)
        )
        return list(self.session.scalars(stmt))

    def create_placeholder(
        self, *, output_id: int, channel: str, approved_by: str | None
    ) -> Publication:
        """Create the one publication row for (output, channel) at approval time.

        The unique (output_id, channel) constraint guarantees a second approval
        or retry cannot create another publication for the same channel.
        """
        existing = self.get(output_id, channel)
        if existing is not None:
            return existing
        publication = Publication(output_id=output_id, channel=channel, approved_by=approved_by)
        self.session.add(publication)
        self.session.flush()
        return publication

    def mark_sent(
        self, publication: Publication, *, message_id: str | None, sent_at: datetime
    ) -> Publication:
        publication.message_id = message_id
        publication.sent_at = sent_at
        self.session.flush()
        return publication

    def count_sent_between(self, *, start: datetime, end: datetime) -> int:
        """Count confirmed publications with sent_at in [start, end)."""
        stmt = select(func.count(Publication.id)).where(
            Publication.sent_at.is_not(None),
            Publication.sent_at >= start,
            Publication.sent_at < end,
        )
        return int(self.session.scalar(stmt) or 0)

    def list_sent_delays(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[tuple[int, datetime, datetime]]:
        """(item_id, fetched_at, sent_at) for confirmed publications, oldest sent first."""
        stmt = (
            select(Item.id, Item.fetched_at, Publication.sent_at)
            .join(Output, Publication.output_id == Output.id)
            .join(Item, Output.item_id == Item.id)
            .where(Publication.sent_at.is_not(None))
            .order_by(Publication.sent_at, Item.id)
        )
        if since is not None:
            stmt = stmt.where(Publication.sent_at >= since)
        if until is not None:
            stmt = stmt.where(Publication.sent_at < until)
        rows = self.session.execute(stmt).all()
        return [
            (int(item_id), fetched_at, sent_at)
            for item_id, fetched_at, sent_at in rows
            if sent_at is not None
        ]


class ApprovalNotificationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, item_id: int, approver_id: str) -> ApprovalNotification | None:
        stmt = select(ApprovalNotification).where(
            ApprovalNotification.item_id == item_id,
            ApprovalNotification.approver_id == approver_id,
        )
        return self.session.scalars(stmt).first()

    def list_for_item(self, item_id: int) -> list[ApprovalNotification]:
        stmt = (
            select(ApprovalNotification)
            .where(ApprovalNotification.item_id == item_id)
            .order_by(ApprovalNotification.id)
        )
        return list(self.session.scalars(stmt))

    def record(
        self,
        *,
        item_id: int,
        approver_id: str,
        message_id: str,
        sent_at: datetime,
    ) -> ApprovalNotification:
        """Record a sent draft once per (item, approver); repeats keep the first row."""
        stmt = (
            pg_insert(ApprovalNotification)
            .values(
                item_id=item_id,
                approver_id=approver_id,
                message_id=message_id,
                sent_at=sent_at,
            )
            .on_conflict_do_nothing(
                index_elements=[ApprovalNotification.item_id, ApprovalNotification.approver_id]
            )
            .returning(ApprovalNotification.id)
        )
        new_id = self.session.scalar(stmt)
        if new_id is None:
            existing = self.get(item_id, approver_id)
            if existing is None:
                raise RuntimeError(
                    f"conflict on notification for item {item_id} approver {approver_id!r}"
                )
            return existing
        notification = self.session.get(ApprovalNotification, new_id)
        if notification is None:
            raise RuntimeError(f"inserted approval notification {new_id} could not be reloaded")
        return notification


class AlertStateRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, alert_key: str, chat_id: str) -> AlertState | None:
        return self.session.get(AlertState, (alert_key, chat_id))

    def list_for_keys(self, alert_keys: Sequence[str]) -> list[AlertState]:
        if not alert_keys:
            return []
        stmt = select(AlertState).where(AlertState.alert_key.in_(list(alert_keys)))
        return list(self.session.scalars(stmt))

    def mark_sent(self, *, alert_key: str, chat_id: str, sent_at: datetime) -> AlertState:
        stmt = (
            pg_insert(AlertState)
            .values(alert_key=alert_key, chat_id=chat_id, last_sent_at=sent_at)
            .on_conflict_do_update(
                index_elements=[AlertState.alert_key, AlertState.chat_id],
                set_={"last_sent_at": sent_at},
            )
        )
        self.session.execute(stmt)
        self.session.flush()
        state = self.get(alert_key, chat_id)
        if state is None:
            raise RuntimeError(f"alert state {alert_key!r}/{chat_id!r} was not stored")
        return state


class SettingRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, key: str) -> Setting | None:
        return self.session.get(Setting, key)

    def get_value(self, key: str) -> object | None:
        row = self.get(key)
        return row.value if row is not None else None

    def list_all(self) -> list[Setting]:
        return list(self.session.scalars(select(Setting).order_by(Setting.key)))

    def values(self) -> dict[str, object]:
        return {row.key: row.value for row in self.list_all()}

    def upsert(
        self,
        key: str,
        value: object,
        *,
        updated_by: str,
        updated_at: datetime | None = None,
    ) -> Setting:
        timestamp = updated_at or utcnow()
        stmt = (
            pg_insert(Setting)
            .values(key=key, value=value, updated_at=timestamp, updated_by=updated_by)
            .on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": value, "updated_at": timestamp, "updated_by": updated_by},
            )
        )
        self.session.execute(stmt)
        self.session.flush()
        row = self.get(key)
        if row is None:
            raise RuntimeError(f"setting {key!r} was not stored")
        return row


class ConfigVersionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, version_id: int) -> ConfigVersion | None:
        return self.session.get(ConfigVersion, version_id)

    def get_active(self) -> ConfigVersion | None:
        stmt = select(ConfigVersion).where(ConfigVersion.is_active.is_(True))
        return self.session.scalars(stmt).first()

    def list_all(self) -> list[ConfigVersion]:
        return list(self.session.scalars(select(ConfigVersion).order_by(ConfigVersion.id)))

    def count(self) -> int:
        return int(self.session.scalar(select(func.count(ConfigVersion.id))) or 0)

    def create_active(
        self,
        *,
        config: dict[str, object],
        created_by: str,
        created_at: datetime | None = None,
        note: str | None = None,
        reverted_from_id: int | None = None,
    ) -> ConfigVersion:
        current = self.get_active()
        if current is not None:
            current.is_active = False
            self.session.flush()
        version = ConfigVersion(
            config=config,
            is_active=True,
            created_at=created_at or utcnow(),
            created_by=created_by,
            note=note,
            reverted_from_id=reverted_from_id,
        )
        self.session.add(version)
        self.session.flush()
        return version


class PromptVersionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, prompt_key: str, version: str) -> PromptVersion | None:
        stmt = select(PromptVersion).where(
            PromptVersion.prompt_key == prompt_key, PromptVersion.version == version
        )
        return self.session.scalars(stmt).first()

    def get_active(self, prompt_key: str) -> PromptVersion | None:
        stmt = select(PromptVersion).where(
            PromptVersion.prompt_key == prompt_key, PromptVersion.is_active.is_(True)
        )
        return self.session.scalars(stmt).first()

    def list_for_key(self, prompt_key: str) -> list[PromptVersion]:
        stmt = (
            select(PromptVersion)
            .where(PromptVersion.prompt_key == prompt_key)
            .order_by(PromptVersion.id)
        )
        return list(self.session.scalars(stmt))

    def create(
        self,
        *,
        prompt_key: str,
        version: str,
        content: str,
        is_active: bool,
        created_by: str,
        created_at: datetime | None = None,
        note: str | None = None,
    ) -> PromptVersion:
        if is_active:
            for existing in self.list_for_key(prompt_key):
                if existing.is_active:
                    existing.is_active = False
            self.session.flush()
        row = PromptVersion(
            prompt_key=prompt_key,
            version=version,
            content=content,
            is_active=is_active,
            created_at=created_at or utcnow(),
            created_by=created_by,
            note=note,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def set_active(self, prompt_key: str, version: str) -> PromptVersion:
        rows = self.list_for_key(prompt_key)
        target = next((row for row in rows if row.version == version), None)
        if target is None:
            raise LookupError(f"prompt {prompt_key!r} version {version!r} not found")
        # Clear the previous active row first so the one-active-per-key partial
        # unique index is never violated while switching versions.
        for row in rows:
            if row is not target and row.is_active:
                row.is_active = False
        self.session.flush()
        target.is_active = True
        self.session.flush()
        return target


class AdminRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, telegram_user_id: int) -> Admin | None:
        return self.session.get(Admin, telegram_user_id)

    def list_all(self) -> list[Admin]:
        return list(self.session.scalars(select(Admin).order_by(Admin.telegram_user_id)))

    def ensure_role(
        self,
        telegram_user_id: int,
        role: str,
        *,
        created_by: str,
        created_at: datetime | None = None,
    ) -> tuple[Admin, bool]:
        if role not in {"owner", "approver"}:
            raise ValueError(f"unknown admin role: {role!r}")
        admin = self.get(telegram_user_id)
        if admin is None:
            admin = Admin(
                telegram_user_id=telegram_user_id,
                role=role,
                created_at=created_at or utcnow(),
                created_by=created_by,
            )
            self.session.add(admin)
            self.session.flush()
            return admin, True
        if admin.role != role:
            admin.role = role
            self.session.flush()
            return admin, True
        return admin, False


class AuditLogRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(
        self,
        *,
        actor: str,
        action: str,
        entity_type: str,
        entity_id: str | None = None,
        old_value: object | None = None,
        new_value: object | None = None,
        details: object | None = None,
        created_at: datetime | None = None,
    ) -> AuditLog:
        row = AuditLog(
            created_at=created_at or utcnow(),
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            old_value=old_value,
            new_value=new_value,
            details=details,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def list_recent(self, limit: int = 100) -> list[AuditLog]:
        stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
        return list(self.session.scalars(stmt))


class ProcessHeartbeatRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, process: str) -> ProcessHeartbeat | None:
        return self.session.get(ProcessHeartbeat, process)

    def list_all(self) -> list[ProcessHeartbeat]:
        stmt = select(ProcessHeartbeat).order_by(ProcessHeartbeat.process)
        return list(self.session.scalars(stmt))

    def start(self, process: str, *, at: datetime | None = None) -> ProcessHeartbeat:
        timestamp = at or utcnow()
        row = self.get(process)
        if row is None:
            row = ProcessHeartbeat(
                process=process,
                started_at=timestamp,
                last_seen_at=timestamp,
                last_cycle_at=None,
                status="running",
                last_error=None,
            )
            self.session.add(row)
        else:
            row.started_at = timestamp
            row.last_seen_at = timestamp
            row.last_cycle_at = None
            row.status = "running"
            row.last_error = None
        self.session.flush()
        return row

    def record(
        self,
        process: str,
        *,
        at: datetime | None = None,
        cycle: bool = False,
        status: str = "running",
        error: str | None = None,
    ) -> ProcessHeartbeat:
        timestamp = at or utcnow()
        row = self.get(process)
        if row is None:
            row = ProcessHeartbeat(
                process=process,
                started_at=timestamp,
                last_seen_at=timestamp,
                last_cycle_at=timestamp if cycle else None,
                status=status,
                last_error=error,
            )
            self.session.add(row)
        else:
            row.last_seen_at = timestamp
            if cycle:
                row.last_cycle_at = timestamp
            row.status = status
            if error is not None:
                row.last_error = error[:MAX_ERROR_LENGTH]
            elif cycle:
                row.last_error = None
        self.session.flush()
        return row


class ItemHistoryRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_for_item(self, item_id: int, *, limit: int = 50, offset: int = 0) -> list[ItemHistory]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        stmt = (
            select(ItemHistory)
            .where(ItemHistory.item_id == item_id)
            .order_by(ItemHistory.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.session.scalars(stmt))

    def count_for_item(self, item_id: int) -> int:
        stmt = select(func.count(ItemHistory.id)).where(ItemHistory.item_id == item_id)
        return int(self.session.scalar(stmt) or 0)


class PipelineControlRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, name: str) -> PipelineControl | None:
        return self.session.get(PipelineControl, name)

    def list_all(self) -> list[PipelineControl]:
        return list(self.session.scalars(select(PipelineControl).order_by(PipelineControl.name)))

    def paused_names(self) -> frozenset[str]:
        stmt = select(PipelineControl.name).where(PipelineControl.paused.is_(True))
        return frozenset(self.session.scalars(stmt))

    def is_stage_paused(self, key: str) -> bool:
        paused = self.paused_names()
        return "global" in paused or key in paused

    def set_paused(
        self,
        name: str,
        paused: bool,
        *,
        updated_by: str,
        updated_at: datetime | None = None,
    ) -> PipelineControl:
        timestamp = updated_at or utcnow()
        stmt = (
            pg_insert(PipelineControl)
            .values(name=name, paused=paused, updated_at=timestamp, updated_by=updated_by)
            .on_conflict_do_update(
                index_elements=[PipelineControl.name],
                set_={"paused": paused, "updated_at": timestamp, "updated_by": updated_by},
            )
        )
        self.session.execute(stmt)
        self.session.flush()
        row = self.get(name)
        if row is None:
            raise RuntimeError(f"pipeline control {name!r} was not stored")
        return row


class ManagerConfirmationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, token: str) -> ManagerConfirmation | None:
        return self.session.get(ManagerConfirmation, token)

    def get_for_update(self, token: str) -> ManagerConfirmation | None:
        stmt = (
            select(ManagerConfirmation).where(ManagerConfirmation.token == token).with_for_update()
        )
        return self.session.scalars(stmt).first()

    def create(
        self,
        *,
        token: str,
        action: str,
        entity_type: str,
        entity_id: str,
        actor: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> ManagerConfirmation:
        row = ManagerConfirmation(
            token=token,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            created_at=created_at,
            expires_at=expires_at,
            used_at=None,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def mark_used(self, row: ManagerConfirmation, *, at: datetime) -> ManagerConfirmation:
        row.used_at = at
        self.session.flush()
        return row

    def invalidate_unused(
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        at: datetime,
    ) -> int:
        """Expire older unused confirmations for the same action/entity."""
        stmt = (
            select(ManagerConfirmation)
            .where(
                ManagerConfirmation.entity_type == entity_type,
                ManagerConfirmation.entity_id == entity_id,
                ManagerConfirmation.action == action,
                ManagerConfirmation.used_at.is_(None),
            )
            .with_for_update()
        )
        rows = list(self.session.scalars(stmt))
        for row in rows:
            row.used_at = at
        self.session.flush()
        return len(rows)


@dataclass(frozen=True, slots=True)
class Repositories:
    """Bundle of repositories sharing one session/transaction."""

    sources: SourceRepository
    google_news_links: GoogleNewsLinkRepository
    items: ItemRepository
    outputs: OutputRepository
    publications: PublicationRepository
    approval_notifications: ApprovalNotificationRepository
    alert_states: AlertStateRepository
    settings: SettingRepository
    config_versions: ConfigVersionRepository
    prompt_versions: PromptVersionRepository
    admins: AdminRepository
    audit_log: AuditLogRepository
    process_heartbeats: ProcessHeartbeatRepository
    item_history: ItemHistoryRepository
    pipeline_controls: PipelineControlRepository
    manager_confirmations: ManagerConfirmationRepository

    @classmethod
    def for_session(cls, session: Session) -> Repositories:
        return cls(
            sources=SourceRepository(session),
            google_news_links=GoogleNewsLinkRepository(session),
            items=ItemRepository(session),
            outputs=OutputRepository(session),
            publications=PublicationRepository(session),
            approval_notifications=ApprovalNotificationRepository(session),
            alert_states=AlertStateRepository(session),
            settings=SettingRepository(session),
            config_versions=ConfigVersionRepository(session),
            prompt_versions=PromptVersionRepository(session),
            admins=AdminRepository(session),
            audit_log=AuditLogRepository(session),
            process_heartbeats=ProcessHeartbeatRepository(session),
            item_history=ItemHistoryRepository(session),
            pipeline_controls=PipelineControlRepository(session),
            manager_confirmations=ManagerConfirmationRepository(session),
        )
