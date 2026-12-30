"""ORM models for the data model in PLAN.md (schema managed only by Alembic)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.statuses import BodyOrigin, ItemStatus, OutputKind
from app.db.base import Base


def utcnow() -> datetime:
    """Timezone-aware current time; all timestamps are stored in UTC."""
    return datetime.now(UTC)


def _pg_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    """Map a StrEnum to a PostgreSQL enum using its values (not member names)."""
    return Enum(
        enum_cls,
        name=name,
        native_enum=True,
        values_callable=lambda cls: [member.value for member in cls],
        validate_strings=True,
    )


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # config slug, e.g. "mehr-fa"
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)  # e.g. "rss"
    url: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    # Seconds between fetches.
    fetch_interval: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300, server_default="300"
    )
    # False for feed-only sources: never fetch article pages for them.
    fetch_pages: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    items: Mapped[list[Item]] = relationship(back_populates="source")


class GoogleNewsLink(Base):
    """Cache of Google News wrapper URL -> publisher URL (or a failed attempt).

    A row is written once per wrapper URL so the same link is never decoded twice.
    """

    __tablename__ = "google_news_links"

    google_url: Mapped[str] = mapped_column(Text, primary_key=True)
    decoded_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        UniqueConstraint("canonical_url", name="uq_items_canonical_url"),
        CheckConstraint("importance BETWEEN 1 AND 5", name="importance_range"),
        Index("ix_items_status_next_retry_at", "status", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_id: Mapped[str] = mapped_column(
        ForeignKey("sources.id", name="fk_items_source_id_sources"), nullable=False
    )
    # Config snapshot pinned when the item was fetched (NULL for legacy/test rows).
    config_version_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "config_versions.id",
            name="fk_items_config_version_id_config_versions",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_origin: Mapped[BodyOrigin] = mapped_column(
        _pg_enum(BodyOrigin, "body_origin"),
        nullable=False,
        default=BodyOrigin.NONE,
        server_default=BodyOrigin.NONE.value,
    )
    language: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    status: Mapped[ItemStatus] = mapped_column(
        _pg_enum(ItemStatus, "item_status"),
        nullable=False,
        default=ItemStatus.NEW,
        server_default=ItemStatus.NEW.value,
    )
    duplicate_of: Mapped[int | None] = mapped_column(
        ForeignKey("items.id", name="fk_items_duplicate_of_items"), nullable=True
    )
    importance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    category: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Vector dimension is enforced by the embedding model later (Phase 4).
    embedding: Mapped[list[float] | None] = mapped_column(Vector(), nullable=True)
    # Provider+model namespace (e.g. "jina:jina-embeddings-v5.1-omni-small") for the stored vector.
    embedding_tag: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped[Source] = relationship(back_populates="items")
    outputs: Mapped[list[Output]] = relationship(back_populates="item")


class Output(Base):
    __tablename__ = "outputs"
    __table_args__ = (
        UniqueConstraint("item_id", "kind", "language", name="uq_outputs_item_id_kind_language"),
        Index("ix_outputs_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.id", name="fk_outputs_item_id_items"), nullable=False
    )
    kind: Mapped[OutputKind] = mapped_column(
        _pg_enum(OutputKind, "output_kind"),
        nullable=False,
        default=OutputKind.SUMMARY,
        server_default=OutputKind.SUMMARY.value,
    )
    language: Mapped[str] = mapped_column(Text, nullable=False)
    title_text: Mapped[str] = mapped_column(Text, nullable=False)
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    item: Mapped[Item] = relationship(back_populates="outputs")
    publications: Mapped[list[Publication]] = relationship(back_populates="output")


class Publication(Base):
    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("output_id", "channel", name="uq_publications_output_id_channel"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    output_id: Mapped[int] = mapped_column(
        ForeignKey("outputs.id", name="fk_publications_output_id_outputs"), nullable=False
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    # Set when the publisher confirms delivery.
    message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Telegram user ID (or "auto" later) of who approved this publication.
    approved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    output: Mapped[Output] = relationship(back_populates="publications")


class AlertState(Base):
    """Last admin alert send per (alert key, chat), persisted for restart-safe cooldowns."""

    __tablename__ = "alert_states"

    alert_key: Mapped[str] = mapped_column(Text, primary_key=True)
    chat_id: Mapped[str] = mapped_column(Text, primary_key=True)
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Setting(Base):
    """Current editable runtime setting value (env key -> JSON value, no secrets)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[object] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_by: Mapped[str] = mapped_column(Text, nullable=False)


class ConfigVersion(Base):
    """Immutable snapshot of runtime configuration; exactly one row is active."""

    __tablename__ = "config_versions"
    __table_args__ = (
        Index(
            "uq_config_versions_active",
            "is_active",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    config: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reverted_from_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "config_versions.id",
            name="fk_config_versions_reverted_from_id_config_versions",
        ),
        nullable=True,
    )


class PromptVersion(Base):
    """Versioned prompt content; one active version per prompt key."""

    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("prompt_key", "version", name="uq_prompt_versions_prompt_key_version"),
        Index(
            "uq_prompt_versions_one_active_per_key",
            "prompt_key",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    prompt_key: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Admin(Base):
    """Telegram admins/roles. Owner rows are seeded from `.env` and cannot be added from chat."""

    __tablename__ = "admins"
    __table_args__ = (CheckConstraint("role IN ('owner', 'approver')", name="role_valid"),)

    telegram_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)


class AuditLog(Base):
    """Append-only record of configuration/admin changes (who, what, old, new, when)."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    old_value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    details: Mapped[object | None] = mapped_column(JSONB, nullable=True)


class ProcessHeartbeat(Base):
    """Last seen/cycle info written by each long-running process (manager health view)."""

    __tablename__ = "process_heartbeats"

    process: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_cycle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="running", server_default="running"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApprovalNotification(Base):
    """A draft sent to an approver; one row per (item, approver) prevents resends."""

    __tablename__ = "approval_notifications"
    __table_args__ = (
        UniqueConstraint(
            "item_id",
            "approver_id",
            name="uq_approval_notifications_item_id_approver_id",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.id", name="fk_approval_notifications_item_id_items"), nullable=False
    )
    # Telegram user ID of the approver who received the draft message.
    approver_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Telegram message ID of the draft message with Approve/Reject buttons.
    message_id: Mapped[str] = mapped_column(Text, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PipelineControl(Base):
    """Operational pause/resume flag per global or stage control key."""

    __tablename__ = "pipeline_controls"
    __table_args__ = (
        CheckConstraint(
            "name IN ('global', 'fetch', 'extract', 'dedupe', 'select', "
            "'write', 'submit', 'notify', 'send')",
            name="name_valid",
        ),
    )

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    paused: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_by: Mapped[str] = mapped_column(Text, nullable=False)


class ItemHistory(Base):
    """Append-only item lifecycle/action history shown by the manager bot."""

    __tablename__ = "item_history"
    __table_args__ = (Index("ix_item_history_item_id_id", "item_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.id", name="fk_item_history_item_id_items", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    from_status: Mapped[ItemStatus | None] = mapped_column(
        _pg_enum(ItemStatus, "item_status"), nullable=True
    )
    to_status: Mapped[ItemStatus | None] = mapped_column(
        _pg_enum(ItemStatus, "item_status"), nullable=True
    )
    details: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)


class ManagerConfirmation(Base):
    """Single-use confirmation token for dangerous manager actions."""

    __tablename__ = "manager_confirmations"
    __table_args__ = (Index("ix_manager_confirmations_created_at", "created_at"),)

    token: Mapped[str] = mapped_column(Text, primary_key=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
