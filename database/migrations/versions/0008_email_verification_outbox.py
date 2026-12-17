"""Add email verification columns, hashed verification tokens, and transactional email outbox.

Revision ID: 0008_email_verification_outbox
Revises: 0007_hybrid_hardening
Create Date: 2026-12-17

Migration Policy for Existing Accounts:
  All pre-existing `user_accounts` rows present prior to this migration are explicitly
  backfilled with `email_verified = TRUE` and `email_verified_at = created_at` so existing
  users are never accidentally locked out when `EMAIL_VERIFICATION_REQUIRED=true` is enabled.
  Newly registered accounts default to `email_verified = FALSE` until verified via single-use token.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0008_email_verification_outbox"
down_revision = "0007_hybrid_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "user_accounts" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("user_accounts")}
        if "email_verified" not in existing_cols:
            op.add_column(
                "user_accounts",
                sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
            )
        if "email_verified_at" not in existing_cols:
            op.add_column(
                "user_accounts",
                sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
            )
        # Preserve access for pre-existing accounts during migration.
        op.execute(
            sa.text(
                "UPDATE user_accounts SET email_verified = TRUE, "
                "email_verified_at = COALESCE(email_verified_at, created_at) "
                "WHERE email_verified = FALSE"
            )
        )

    if "email_verification_tokens" not in existing_tables:
        op.create_table(
            "email_verification_tokens",
            sa.Column("token_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("user_accounts.user_id"), nullable=False),
            sa.Column("token_hash", sa.String(128), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_email_verification_tokens_user_id", "email_verification_tokens", ["user_id"])
        op.create_index("ix_email_verification_tokens_token_hash", "email_verification_tokens", ["token_hash"], unique=True)

    if "email_delivery_outbox" not in existing_tables:
        op.create_table(
            "email_delivery_outbox",
            sa.Column("delivery_id", sa.String(64), primary_key=True),
            sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("user_accounts.user_id"), nullable=True),
            sa.Column("recipient_email", sa.String(255), nullable=False),
            sa.Column("template_name", sa.String(64), nullable=False),
            sa.Column("subject", sa.String(255), nullable=False),
            sa.Column("html_body", sa.Text(), nullable=False),
            sa.Column("text_body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
            sa.Column("provider", sa.String(32), nullable=False, server_default="resend"),
            sa.Column("provider_message_id", sa.String(128), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_email_outbox_status_retry", "email_delivery_outbox", ["status", "next_retry_at"])
        op.create_index("ix_email_delivery_outbox_user_id", "email_delivery_outbox", ["user_id"])
        op.create_index("ix_email_delivery_outbox_provider_message_id", "email_delivery_outbox", ["provider_message_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "email_delivery_outbox" in existing_tables:
        op.drop_table("email_delivery_outbox")
    if "email_verification_tokens" in existing_tables:
        op.drop_table("email_verification_tokens")
    if "user_accounts" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("user_accounts")}
        if "email_verified_at" in existing_cols:
            op.drop_column("user_accounts", "email_verified_at")
        if "email_verified" in existing_cols:
            op.drop_column("user_accounts", "email_verified")
