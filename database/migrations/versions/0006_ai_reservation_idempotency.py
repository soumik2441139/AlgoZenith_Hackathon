"""Add ai_spend_reservations table for unique reservation IDs and idempotent settlement.

Revision ID: 0006_ai_reservation_idempotency
Revises: 0005_hybrid_outbox_ai_ledger
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0006_ai_reservation_idempotency"
down_revision = "0005_hybrid_outbox_ai_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "ai_spend_reservations" not in tables:
        op.create_table(
            "ai_spend_reservations",
            sa.Column("reservation_id", sa.String(length=64), primary_key=True),
            sa.Column("actor_id", sa.String(length=128), nullable=False),
            sa.Column("day_window", sa.String(length=32), nullable=False),
            sa.Column("month_window", sa.String(length=32), nullable=False),
            sa.Column("attempt_kind", sa.String(length=32), nullable=False, server_default="primary"),
            sa.Column("reserved_usd", sa.Float(), nullable=False),
            sa.Column("actual_usd", sa.Float(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="reserved"),
            sa.Column("billing_outcome", sa.String(length=32), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_ai_spend_reservations_actor_id", "ai_spend_reservations", ["actor_id"])
        op.create_index("ix_ai_spend_reservations_status", "ai_spend_reservations", ["status"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "ai_spend_reservations" in set(insp.get_table_names()):
        op.drop_table("ai_spend_reservations")
