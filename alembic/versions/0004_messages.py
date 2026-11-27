"""messages, conversation summary and customer name

Revision ID: 0004_messages
Revises: 0003_appointments
Create Date: 2026-11-27

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_messages"
down_revision: str | None = "0003_appointments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("customer_name", sa.String(length=200), nullable=True))
    op.add_column("conversations", sa.Column("summary", sa.Text(), nullable=True))

    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("business_slug", sa.String(length=64), nullable=False),
        sa.Column(
            "conversation_id",
            sa.Integer(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("wa_message_id", sa.String(length=160), nullable=True),
        sa.Column("direction", sa.String(length=10), nullable=False),
        sa.Column("role", sa.String(length=10), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "business_slug",
            "wa_message_id",
            name="uq_messages_business_wa_message_id",
        ),
    )
    op.create_index(
        "ix_messages_conversation_created",
        "messages",
        ["business_slug", "conversation_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_messages_conversation_created", table_name="messages")
    op.drop_table("messages")
    op.drop_column("conversations", "summary")
    op.drop_column("conversations", "customer_name")
