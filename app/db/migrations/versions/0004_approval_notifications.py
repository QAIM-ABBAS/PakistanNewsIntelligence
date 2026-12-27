"""approval notifications: track drafts sent to each approver

Revision ID: 0004_approval_notifications
Revises: 0003_outputs_created_at
Create Date: 2026-12-27 14:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_approval_notifications"
down_revision: str | None = "0003_outputs_created_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approval_notifications",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("item_id", sa.BigInteger(), nullable=False),
        sa.Column("approver_id", sa.Text(), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_approval_notifications"),
        sa.ForeignKeyConstraint(
            ["item_id"], ["items.id"], name="fk_approval_notifications_item_id_items"
        ),
        sa.UniqueConstraint(
            "item_id",
            "approver_id",
            name="uq_approval_notifications_item_id_approver_id",
        ),
    )


def downgrade() -> None:
    op.drop_table("approval_notifications")
