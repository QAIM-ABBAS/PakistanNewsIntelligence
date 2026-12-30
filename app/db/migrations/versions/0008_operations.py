"""operations: pipeline controls, item history, manager confirmations

Revision ID: 0008_operations
Revises: 0007_config_foundation
Create Date: 2026-12-30 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_operations"
down_revision: str | None = "0007_config_foundation"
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
item_status = postgresql.ENUM(*ITEM_STATUS_VALUES, name="item_status", create_type=False)


def upgrade() -> None:
    op.create_table(
        "pipeline_controls",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "name IN ('global', 'fetch', 'extract', 'dedupe', 'select', "
            "'write', 'submit', 'notify', 'send')",
            name="name_valid",
        ),
        sa.PrimaryKeyConstraint("name", name="pk_pipeline_controls"),
    )

    op.create_table(
        "item_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("item_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("from_status", item_status, nullable=True),
        sa.Column("to_status", item_status, nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["items.id"],
            name="fk_item_history_item_id_items",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_item_history"),
    )
    op.create_index("ix_item_history_item_id_id", "item_history", ["item_id", "id"])

    op.create_table(
        "manager_confirmations",
        sa.Column("token", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("token", name="pk_manager_confirmations"),
    )
    op.create_index("ix_manager_confirmations_created_at", "manager_confirmations", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_manager_confirmations_created_at", table_name="manager_confirmations")
    op.drop_table("manager_confirmations")
    op.drop_index("ix_item_history_item_id_id", table_name="item_history")
    op.drop_table("item_history")
    op.drop_table("pipeline_controls")
