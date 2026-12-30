"""alert states: persist admin alert cooldowns across restarts

Revision ID: 0006_alert_states
Revises: 0005_item_embedding_tag
Create Date: 2026-12-30 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_alert_states"
down_revision: str | None = "0005_item_embedding_tag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_states",
        sa.Column("alert_key", sa.Text(), nullable=False),
        sa.Column("chat_id", sa.Text(), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("alert_key", "chat_id", name="pk_alert_states"),
    )


def downgrade() -> None:
    op.drop_table("alert_states")
