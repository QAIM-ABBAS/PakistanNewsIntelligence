"""outputs creation timestamp for daily spend accounting

Revision ID: 0003_outputs_created_at
Revises: 0002_google_news_links
Create Date: 2026-12-27 12:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_outputs_created_at"
down_revision: str | None = "0002_google_news_links"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "outputs",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_outputs_created_at", "outputs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_outputs_created_at", table_name="outputs")
    op.drop_column("outputs", "created_at")
