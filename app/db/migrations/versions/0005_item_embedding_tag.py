"""item embedding provider/model tag for cache safety

Revision ID: 0005_item_embedding_tag
Revises: 0004_approval_notifications
Create Date: 2026-12-28 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_item_embedding_tag"
down_revision: str | None = "0004_approval_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("items", sa.Column("embedding_tag", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("items", "embedding_tag")
