"""appointment reminders, late notices and owner alerts

Revision ID: 0007_reminders
Revises: 0006_marketing_opt_out
Create Date: 2026-12-01

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_reminders"
down_revision: str | None = "0006_marketing_opt_out"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "appointments",
        sa.Column("attendance_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("late_notified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("appointments", sa.Column("late_minutes", sa.Integer(), nullable=True))
    op.add_column(
        "appointments",
        sa.Column("reminder_day_before_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("reminder_30m_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column(
            "payment_status",
            sa.String(length=20),
            nullable=False,
            server_default="not_required",
        ),
    )
    op.add_column(
        "appointments",
        sa.Column("payment_amount_cents", sa.Integer(), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("payment_method", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "appointments",
        sa.Column("payment_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "owner_alert_preferences",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("business_slug", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "business_slug",
            "event_type",
            name="uq_owner_alert_preferences_business_event",
        ),
    )
    op.create_table(
        "owner_alert_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("business_slug", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=True),
        sa.Column("appointment_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("dedupe_key", name="uq_owner_alert_logs_dedupe_key"),
    )
    op.create_index(
        "ix_owner_alert_logs_business_created",
        "owner_alert_logs",
        ["business_slug", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_owner_alert_logs_business_created", table_name="owner_alert_logs")
    op.drop_table("owner_alert_logs")
    op.drop_table("owner_alert_preferences")
    for column in (
        "payment_confirmed_at",
        "payment_method",
        "payment_amount_cents",
        "payment_status",
        "reminder_30m_sent_at",
        "reminder_day_before_sent_at",
        "late_minutes",
        "late_notified_at",
        "attendance_confirmed_at",
    ):
        op.drop_column("appointments", column)
