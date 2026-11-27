"""appointments and Google Calendar sync

Revision ID: 0003_appointments
Revises: 0002_conversations
Create Date: 2026-11-27

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_appointments"
down_revision: str | None = "0002_conversations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "appointments",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("business_slug", sa.String(length=64), nullable=False),
        sa.Column("professional_id", sa.String(length=64), nullable=False),
        sa.Column("service_id", sa.String(length=64), nullable=False),
        sa.Column("customer_wa_id", sa.String(length=20), nullable=False),
        sa.Column("customer_name", sa.String(length=200), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("calendar_event_id", sa.String(length=200), nullable=True),
        sa.Column("calendar_sync_status", sa.String(length=20), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_appointments_business_start",
        "appointments",
        ["business_slug", "starts_at"],
    )
    op.create_index(
        "ix_appointments_business_customer",
        "appointments",
        ["business_slug", "customer_wa_id"],
    )
    op.create_index(
        "uq_appointments_confirmed_start",
        "appointments",
        ["business_slug", "professional_id", "starts_at"],
        unique=True,
        sqlite_where=sa.text("status = 'confirmed'"),
        postgresql_where=sa.text("status = 'confirmed'"),
    )


def downgrade() -> None:
    op.drop_index("uq_appointments_confirmed_start", table_name="appointments")
    op.drop_index("ix_appointments_business_customer", table_name="appointments")
    op.drop_index("ix_appointments_business_start", table_name="appointments")
    op.drop_table("appointments")
