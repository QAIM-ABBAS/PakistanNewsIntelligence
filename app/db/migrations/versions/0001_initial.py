"""initial schema: sources, items, outputs, publications

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-27 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ITEM_STATUS_VALUES = (
    "new",
    "extracted",
    "deduped",
    "selected",
    "ready",
    "pending_approval",
    "approved",
    "sending",
    "published",
    "duplicate",
    "irrelevant",
    "rejected",
    "failed",
)
BODY_ORIGIN_VALUES = ("feed", "page", "none")
OUTPUT_KIND_VALUES = ("summary", "report")

item_status = postgresql.ENUM(*ITEM_STATUS_VALUES, name="item_status", create_type=False)
body_origin = postgresql.ENUM(*BODY_ORIGIN_VALUES, name="body_origin", create_type=False)
output_kind = postgresql.ENUM(*OUTPUT_KIND_VALUES, name="output_kind", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    for enum_type in (body_origin, item_status, output_kind):
        enum_type.create(bind, checkfirst=True)

    op.create_table(
        "sources",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("fetch_interval", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("fetch_pages", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_sources"),
    )

    op.create_table(
        "items",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("body_origin", body_origin, nullable=False, server_default="none"),
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("status", item_status, nullable=False, server_default="new"),
        sa.Column("duplicate_of", sa.BigInteger(), nullable=True),
        sa.Column("importance", sa.Integer(), nullable=True),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("embedding", Vector(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_items"),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], name="fk_items_source_id_sources"),
        sa.ForeignKeyConstraint(["duplicate_of"], ["items.id"], name="fk_items_duplicate_of_items"),
        sa.UniqueConstraint("canonical_url", name="uq_items_canonical_url"),
        sa.CheckConstraint("importance BETWEEN 1 AND 5", name="ck_items_importance_range"),
    )
    op.create_index("ix_items_status_next_retry_at", "items", ["status", "next_retry_at"])

    op.create_table(
        "outputs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("item_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", output_kind, nullable=False, server_default="summary"),
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("title_text", sa.Text(), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("id", name="pk_outputs"),
        sa.ForeignKeyConstraint(["item_id"], ["items.id"], name="fk_outputs_item_id_items"),
        sa.UniqueConstraint("item_id", "kind", "language", name="uq_outputs_item_id_kind_language"),
    )

    op.create_table(
        "publications",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("output_id", sa.BigInteger(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=True),
        sa.Column("approved_by", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_publications"),
        sa.ForeignKeyConstraint(
            ["output_id"], ["outputs.id"], name="fk_publications_output_id_outputs"
        ),
        sa.UniqueConstraint("output_id", "channel", name="uq_publications_output_id_channel"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_table("publications")
    op.drop_table("outputs")
    op.drop_table("items")
    op.drop_table("sources")
    for enum_type in (output_kind, body_origin, item_status):
        enum_type.drop(bind, checkfirst=True)
