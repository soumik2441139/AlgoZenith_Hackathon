"""Add durable async_jobs queue and worker_runtime_ledger tables for PAYG worker lifecycle.

Revision ID: 0003_async_jobs_worker
Revises: 0002_schema_integrity
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_async_jobs_worker"
down_revision = "0002_schema_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "async_jobs",
        sa.Column("job_id", sa.String(length=64), primary_key=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("profile_id", sa.String(length=64), sa.ForeignKey("profiles.profile_id"), nullable=False),
        sa.Column("problem_id", sa.String(length=64), sa.ForeignKey("problems.problem_id"), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="programmer"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("deadline_seconds", sa.Integer(), nullable=False, server_default="150"),
        sa.Column("result_summary", sa.JSON(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_async_jobs_idempotency_key", "async_jobs", ["idempotency_key"])
    op.create_index("ix_async_jobs_profile_id", "async_jobs", ["profile_id"])
    op.create_index("ix_async_jobs_problem_id", "async_jobs", ["problem_id"])
    op.create_index("ix_async_jobs_status", "async_jobs", ["status"])
    op.create_index("ix_async_jobs_worker_id", "async_jobs", ["worker_id"])
    op.create_index("ix_async_jobs_lease_expires_at", "async_jobs", ["lease_expires_at"])
    op.create_index("ix_async_jobs_created_at", "async_jobs", ["created_at"])

    op.create_table(
        "worker_runtime_ledger",
        sa.Column("pool_id", sa.String(length=64), primary_key=True),
        sa.Column("day_utc", sa.String(length=16), nullable=False),
        sa.Column("month_utc", sa.String(length=16), nullable=False),
        sa.Column("daily_runtime_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("monthly_runtime_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("vm_state", sa.String(length=32), nullable=False, server_default="deallocated"),
        sa.Column("active_boot_id", sa.String(length=64), nullable=True),
        sa.Column("last_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emergency_stop", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("worker_runtime_ledger")
    op.drop_index("ix_async_jobs_created_at", table_name="async_jobs")
    op.drop_index("ix_async_jobs_lease_expires_at", table_name="async_jobs")
    op.drop_index("ix_async_jobs_worker_id", table_name="async_jobs")
    op.drop_index("ix_async_jobs_status", table_name="async_jobs")
    op.drop_index("ix_async_jobs_problem_id", table_name="async_jobs")
    op.drop_index("ix_async_jobs_profile_id", table_name="async_jobs")
    op.drop_index("ix_async_jobs_idempotency_key", table_name="async_jobs")
    op.drop_table("async_jobs")
