"""Add transactional job_dispatch_outbox and PostgreSQL-backed ai_spend_ledger tables.

Revision ID: 0005_hybrid_outbox_ai_ledger
Revises: 0004_payg_fencing_accounting
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005_hybrid_outbox_ai_ledger"
down_revision = "0004_payg_fencing_accounting"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "job_dispatch_outbox" not in tables:
        op.create_table(
            "job_dispatch_outbox",
            sa.Column("outbox_id", sa.String(length=64), primary_key=True),
            sa.Column("job_id", sa.String(length=64), sa.ForeignKey("async_jobs.job_id"), nullable=False),
            sa.Column("provider", sa.String(length=32), nullable=False, server_default="qstash"),
            sa.Column("destination_url", sa.Text(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_job_dispatch_outbox_job_id", "job_dispatch_outbox", ["job_id"])
        op.create_index("ix_job_dispatch_outbox_status", "job_dispatch_outbox", ["status"])
        op.create_index("ix_job_dispatch_outbox_next_attempt_at", "job_dispatch_outbox", ["next_attempt_at"])

    if "ai_spend_ledger" not in tables:
        op.create_table(
            "ai_spend_ledger",
            sa.Column("scope_key", sa.String(length=128), primary_key=True),
            sa.Column("window_key", sa.String(length=32), primary_key=True),
            sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("reserved_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("spent_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "ai_spend_ledger" in tables:
        op.drop_table("ai_spend_ledger")
    if "job_dispatch_outbox" in tables:
        op.drop_table("job_dispatch_outbox")
