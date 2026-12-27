"""Google News decoded-link cache

Revision ID: 0002_google_news_links
Revises: 0001_initial
Create Date: 2026-12-27 10:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_google_news_links"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "google_news_links",
        sa.Column("google_url", sa.Text(), nullable=False),
        sa.Column("decoded_url", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("google_url", name="pk_google_news_links"),
    )


def downgrade() -> None:
    op.drop_table("google_news_links")
