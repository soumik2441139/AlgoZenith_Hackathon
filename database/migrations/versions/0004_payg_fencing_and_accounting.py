"""Add worker fencing tokens, atomic capacity reservation, and wall-clock billing cursor.

Revision ID: 0004_payg_fencing_accounting
Revises: 0003_async_jobs_worker
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_payg_fencing_accounting"
down_revision = "0003_async_jobs_worker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    job_cols = {c["name"] for c in insp.get_columns("async_jobs")}
    if "lease_token" not in job_cols:
        op.add_column("async_jobs", sa.Column("lease_token", sa.String(length=64), nullable=True))
    if "reserved_seconds" not in job_cols:
        op.add_column(
            "async_jobs",
            sa.Column("reserved_seconds", sa.Integer(), nullable=False, server_default="0"),
        )
    job_indexes = {idx["name"] for idx in insp.get_indexes("async_jobs")}
    if "ix_async_jobs_lease_token" not in job_indexes:
        op.create_index("ix_async_jobs_lease_token", "async_jobs", ["lease_token"])

    ledger_cols = {c["name"] for c in insp.get_columns("worker_runtime_ledger")}
    if "reserved_runtime_seconds" not in ledger_cols:
        op.add_column(
            "worker_runtime_ledger",
            sa.Column("reserved_runtime_seconds", sa.Integer(), nullable=False, server_default="0"),
        )
    if "last_billed_at" not in ledger_cols:
        op.add_column(
            "worker_runtime_ledger",
            sa.Column("last_billed_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    ledger_cols = {c["name"] for c in insp.get_columns("worker_runtime_ledger")}
    with op.batch_alter_table("worker_runtime_ledger") as batch:
        if "last_billed_at" in ledger_cols:
            batch.drop_column("last_billed_at")
        if "reserved_runtime_seconds" in ledger_cols:
            batch.drop_column("reserved_runtime_seconds")

    job_indexes = {idx["name"] for idx in insp.get_indexes("async_jobs")}
    if "ix_async_jobs_lease_token" in job_indexes:
        op.drop_index("ix_async_jobs_lease_token", table_name="async_jobs")
    job_cols = {c["name"] for c in insp.get_columns("async_jobs")}
    with op.batch_alter_table("async_jobs") as batch:
        if "reserved_seconds" in job_cols:
            batch.drop_column("reserved_seconds")
        if "lease_token" in job_cols:
            batch.drop_column("lease_token")
