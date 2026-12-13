"""Initial production foundation schema baseline (explicit historical DDL).

Revision ID: 0001_initial_foundation
Revises:
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "profiles",
        sa.Column("profile_id", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("preferences", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "user_accounts",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_accounts_email", "user_accounts", ["email"], unique=True)
    op.create_table(
        "user_sessions",
        sa.Column("session_id", sa.String(64), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("user_accounts.user_id"), nullable=True),
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
        sa.Column("is_anonymous", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_token_hash", "user_sessions", ["token_hash"], unique=True)
    op.create_index("ix_user_sessions_profile_expires", "user_sessions", ["profile_id", "expires_at"])
    op.create_table(
        "problems",
        sa.Column("problem_id", sa.String(64), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("difficulty", sa.String(32), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("input_format", sa.Text(), nullable=False),
        sa.Column("output_format", sa.Text(), nullable=False),
        sa.Column("constraints", sa.JSON(), nullable=False),
        sa.Column("formal_schema", sa.JSON(), nullable=False),
        sa.Column("sample_cases", sa.JSON(), nullable=False),
        sa.Column("default_strategies", sa.JSON(), nullable=False),
        sa.Column("hints", sa.JSON(), nullable=False),
        sa.Column("reference_solution", sa.Text(), nullable=False),
        sa.Column("flawed_candidate", sa.Text(), nullable=False),
        sa.Column("known_counterexamples", sa.JSON(), nullable=False),
        sa.Column("extra_mutants", sa.JSON(), nullable=False),
        sa.Column("supported_languages", sa.JSON(), nullable=False),
        sa.Column("is_curated", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "submissions",
        sa.Column("submission_id", sa.String(64), primary_key=True),
        sa.Column("problem_id", sa.String(64), sa.ForeignKey("problems.problem_id"), nullable=False),
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
        sa.Column("source_code", sa.Text(), nullable=False),
        sa.Column("language", sa.String(32), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("parent_submission_id", sa.String(64), nullable=True),
        sa.Column("label", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "validation_sessions",
        sa.Column("session_id", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("problem_id", sa.String(64), sa.ForeignKey("problems.problem_id"), nullable=False),
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
        sa.Column("submission_id", sa.String(64), sa.ForeignKey("submissions.submission_id"), nullable=True),
        sa.Column("workflow_status", sa.String(32), nullable=False),
        sa.Column("verdict", sa.String(64), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("data_source", sa.String(32), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("stages", sa.JSON(), nullable=False),
        sa.Column("summary_metrics", sa.JSON(), nullable=False),
        sa.Column("service_status", sa.JSON(), nullable=False),
        sa.Column("explanation", sa.JSON(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_session_profile_started", "validation_sessions", ["profile_id", "started_at"])
    op.create_table(
        "test_results",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("validation_sessions.session_id"), nullable=False),
        sa.Column("test_id", sa.String(64), nullable=False),
        sa.Column("strategy_id", sa.String(64), nullable=False),
        sa.Column("input_data", sa.Text(), nullable=False),
        sa.Column("expected_output", sa.Text(), nullable=True),
        sa.Column("actual_output", sa.Text(), nullable=True),
        sa.Column("verdict", sa.String(32), nullable=False),
        sa.Column("runtime_ms", sa.Float(), nullable=True),
        sa.Column("memory_kb", sa.Integer(), nullable=True),
        sa.Column("diagnostics", sa.Text(), nullable=True),
        sa.Column("counterexample", sa.JSON(), nullable=True),
    )
    op.create_table(
        "ai_analyses",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("validation_sessions.session_id"), nullable=False, unique=True),
        sa.Column("suspected_weaknesses", sa.JSON(), nullable=False),
        sa.Column("recommended_strategies", sa.JSON(), nullable=False),
        sa.Column("verification_status", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(64), nullable=True),
        sa.Column("model", sa.String(64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("diagnostics", sa.Text(), nullable=True),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("data_source", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "mistakes",
        sa.Column("mistake_id", sa.String(64), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("problem_id", sa.String(64), nullable=False),
        sa.Column("submission_id", sa.String(64), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("last_session_id", sa.String(64), nullable=False),
        sa.Column("affected_problems", sa.JSON(), nullable=False),
        sa.Column("counterexample_input", sa.Text(), nullable=True),
        sa.Column("verified_behavior", sa.Text(), nullable=True),
        sa.Column("inferred_explanation", sa.Text(), nullable=True),
        sa.Column("hints", sa.JSON(), nullable=False),
        sa.Column("classification_status", sa.String(32), nullable=False),
        sa.Column("correction_status", sa.String(32), nullable=False),
        sa.Column("recurrence_count", sa.Integer(), nullable=False),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_mistake_profile_last_obs", "mistakes", ["profile_id", "last_observed_at"])
    op.create_table(
        "mutation_reports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("validation_sessions.session_id"), nullable=False, unique=True),
        sa.Column("total_mutants", sa.Integer(), nullable=False),
        sa.Column("executable_mutants", sa.Integer(), nullable=False),
        sa.Column("compilation_invalid_mutants", sa.Integer(), nullable=False),
        sa.Column("detected_mutants", sa.Integer(), nullable=False),
        sa.Column("surviving_mutants", sa.Integer(), nullable=False),
        sa.Column("inconclusive_mutants", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("mutation_detection_rate_available", sa.Boolean(), nullable=False),
        sa.Column("mutation_detection_rate", sa.Float(), nullable=True),
        sa.Column("tests_generated", sa.Integer(), nullable=False),
        sa.Column("tests_executed", sa.Integer(), nullable=False),
        sa.Column("mutants", sa.JSON(), nullable=False),
        sa.Column("matrix", sa.JSON(), nullable=False),
        sa.Column("diagnostics", sa.Text(), nullable=True),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("data_source", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "usage_quotas",
        sa.Column("day_utc", sa.String(16), primary_key=True),
        sa.Column("bucket", sa.String(64), primary_key=True),
        sa.Column("scope_key", sa.String(128), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    for table in (
        "usage_quotas",
        "mutation_reports",
        "mistakes",
        "ai_analyses",
        "test_results",
        "validation_sessions",
        "submissions",
        "problems",
        "user_sessions",
        "user_accounts",
        "profiles",
    ):
        op.drop_table(table)
