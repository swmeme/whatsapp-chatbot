"""conversations for the 24-hour window

Revision ID: 0002_conversations
Revises: 0001_initial
Create Date: 2026-11-27

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_conversations"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("business_slug", sa.String(length=64), nullable=False),
        sa.Column("wa_id", sa.String(length=20), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "business_slug",
            "wa_id",
            name="uq_conversations_business_wa_id",
        ),
    )
    op.create_index(
        "ix_conversations_business_activity",
        "conversations",
        ["business_slug", "last_inbound_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_business_activity", table_name="conversations")
    op.drop_table("conversations")
