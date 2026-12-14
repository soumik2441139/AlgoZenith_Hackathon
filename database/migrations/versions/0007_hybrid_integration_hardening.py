"""Hybrid integration hardening: outbox leases, durable job finalization, execution spend ledger & cleanup failures.

Revision ID: 0007_hybrid_integration_hardening
Revises: 0006_ai_reservation_idempotency
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0007_hybrid_integration_hardening"
down_revision = "0006_ai_reservation_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "async_jobs" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("async_jobs")}
        if "finalization_status" not in existing_cols:
            op.add_column(
                "async_jobs",
                sa.Column("finalization_status", sa.String(32), nullable=False, server_default="pending"),
            )
            op.create_index("ix_async_jobs_finalization_status", "async_jobs", ["finalization_status"])
        if "finalization_attempts" not in existing_cols:
            op.add_column(
                "async_jobs",
                sa.Column("finalization_attempts", sa.Integer(), nullable=False, server_default="0"),
            )
        if "finalization_error" not in existing_cols:
            op.add_column("async_jobs", sa.Column("finalization_error", sa.Text(), nullable=True))
        if "raw_engine_report" not in existing_cols:
            op.add_column("async_jobs", sa.Column("raw_engine_report", sa.JSON(), nullable=True))
        if "raw_target_status" not in existing_cols:
            op.add_column("async_jobs", sa.Column("raw_target_status", sa.String(32), nullable=True))

    if "job_dispatch_outbox" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("job_dispatch_outbox")}
        if "lease_token" not in existing_cols:
            op.add_column("job_dispatch_outbox", sa.Column("lease_token", sa.String(64), nullable=True))
            op.create_index("ix_job_dispatch_outbox_lease_token", "job_dispatch_outbox", ["lease_token"])
        if "lease_expires_at" not in existing_cols:
            op.add_column(
                "job_dispatch_outbox",
                sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
            )
            op.create_index("ix_job_dispatch_outbox_lease_expires_at", "job_dispatch_outbox", ["lease_expires_at"])

    if "execution_spend_ledger" not in existing_tables:
        op.create_table(
            "execution_spend_ledger",
            sa.Column("provider", sa.String(32), primary_key=True),
            sa.Column("day_utc", sa.String(16), nullable=False),
            sa.Column("month_utc", sa.String(16), nullable=False),
            sa.Column("daily_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("monthly_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("daily_invocations", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("monthly_invocations", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "execution_spend_reservations" not in existing_tables:
        op.create_table(
            "execution_spend_reservations",
            sa.Column("reservation_id", sa.String(64), primary_key=True),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("day_utc", sa.String(16), nullable=False),
            sa.Column("month_utc", sa.String(16), nullable=False),
            sa.Column("reserved_usd", sa.Float(), nullable=False),
            sa.Column("settled_usd", sa.Float(), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="reserved"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_execution_spend_reservations_provider", "execution_spend_reservations", ["provider"])
        op.create_index("ix_execution_spend_reservations_status", "execution_spend_reservations", ["status"])

    if "sandbox_cleanup_failures" not in existing_tables:
        op.create_table(
            "sandbox_cleanup_failures",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("provider", sa.String(32), nullable=False, server_default="modal"),
            sa.Column("sandbox_id", sa.String(128), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_sandbox_cleanup_failures_sandbox_id", "sandbox_cleanup_failures", ["sandbox_id"])
        op.create_index("ix_sandbox_cleanup_failures_resolved", "sandbox_cleanup_failures", ["resolved"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "sandbox_cleanup_failures" in existing_tables:
        op.drop_table("sandbox_cleanup_failures")
    if "execution_spend_reservations" in existing_tables:
        op.drop_table("execution_spend_reservations")
    if "execution_spend_ledger" in existing_tables:
        op.drop_table("execution_spend_ledger")

    if "job_dispatch_outbox" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("job_dispatch_outbox")}
        with op.batch_alter_table("job_dispatch_outbox") as batch_op:
            if "lease_expires_at" in existing_cols:
                batch_op.drop_index("ix_job_dispatch_outbox_lease_expires_at")
                batch_op.drop_column("lease_expires_at")
            if "lease_token" in existing_cols:
                batch_op.drop_index("ix_job_dispatch_outbox_lease_token")
                batch_op.drop_column("lease_token")

    if "async_jobs" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("async_jobs")}
        with op.batch_alter_table("async_jobs") as batch_op:
            if "raw_target_status" in existing_cols:
                batch_op.drop_column("raw_target_status")
            if "raw_engine_report" in existing_cols:
                batch_op.drop_column("raw_engine_report")
            if "finalization_error" in existing_cols:
                batch_op.drop_column("finalization_error")
            if "finalization_attempts" in existing_cols:
                batch_op.drop_column("finalization_attempts")
            if "finalization_status" in existing_cols:
                batch_op.drop_index("ix_async_jobs_finalization_status")
                batch_op.drop_column("finalization_status")
