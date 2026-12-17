"""Add email OTP challenges, password-reset authorizations, and encrypted outbox columns.

Revision ID: 0010_email_otp_encrypted_outbox
Revises: 0009_external_integrations
Create Date: 2026-12-17

Migration Policy:
  - Strictly additive and backward-compatible with existing `user_accounts` and
    `email_verification_tokens`.
  - Never resets existing verified users or drops unrelated tables.
  - Enforces a PostgreSQL partial unique index on `email_otp_challenges(user_id, purpose)`
    where `used_at IS NULL AND invalidated_at IS NULL` to guarantee at most one active
    challenge per account and verification purpose under concurrent multi-replica load.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0010_email_otp_encrypted_outbox"
down_revision = "0009_external_integrations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    # 1. Additive encryption & claim-lease columns on `email_delivery_outbox`
    if "email_delivery_outbox" in existing_tables:
        existing_cols = {c["name"] for c in inspector.get_columns("email_delivery_outbox")}
        additions = [
            ("is_sensitive", sa.Column("is_sensitive", sa.Boolean(), nullable=False, server_default=sa.false())),
            ("encrypted_payload", sa.Column("encrypted_payload", sa.Text(), nullable=True)),
            ("encryption_key_version", sa.Column("encryption_key_version", sa.String(16), nullable=True)),
            ("payload_purged_at", sa.Column("payload_purged_at", sa.DateTime(timezone=True), nullable=True)),
            ("expires_at", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)),
            ("claimed_by", sa.Column("claimed_by", sa.String(128), nullable=True)),
            ("claim_expires_at", sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True)),
        ]
        for col_name, col in additions:
            if col_name not in existing_cols:
                op.add_column("email_delivery_outbox", col)
        existing_indexes = {ix["name"] for ix in inspector.get_indexes("email_delivery_outbox")}
        if "ix_email_outbox_claim" not in existing_indexes:
            op.create_index("ix_email_outbox_claim", "email_delivery_outbox", ["status", "claim_expires_at"])

    # 2. `email_otp_challenges`
    if "email_otp_challenges" not in existing_tables:
        op.create_table(
            "email_otp_challenges",
            sa.Column("challenge_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("user_accounts.user_id"), nullable=False),
            sa.Column("purpose", sa.String(32), nullable=False),
            sa.Column("otp_hash", sa.String(128), nullable=False),
            sa.Column("key_version", sa.String(16), nullable=False, server_default="v1"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("invalidation_reason", sa.String(64), nullable=True),
            sa.Column("delivery_id", sa.String(64), sa.ForeignKey("email_delivery_outbox.delivery_id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_email_otp_challenges_user_id", "email_otp_challenges", ["user_id"])
        op.create_index("ix_email_otp_challenges_purpose", "email_otp_challenges", ["purpose"])
        op.create_index(
            "ix_email_otp_user_purpose_created",
            "email_otp_challenges",
            ["user_id", "purpose", "created_at"],
        )
        op.create_index("ix_email_otp_expires_at", "email_otp_challenges", ["expires_at"])
        op.create_index("ix_email_otp_delivery_id", "email_otp_challenges", ["delivery_id"])
        op.create_index(
            "uq_email_otp_active_user_purpose",
            "email_otp_challenges",
            ["user_id", "purpose"],
            unique=True,
            postgresql_where=sa.text("used_at IS NULL AND invalidated_at IS NULL"),
            sqlite_where=sa.text("used_at IS NULL AND invalidated_at IS NULL"),
        )

    # 3. `password_reset_authorizations` (P1)
    if "password_reset_authorizations" not in existing_tables:
        op.create_table(
            "password_reset_authorizations",
            sa.Column("reset_token_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("user_accounts.user_id"), nullable=False),
            sa.Column(
                "challenge_id",
                sa.String(64),
                sa.ForeignKey("email_otp_challenges.challenge_id"),
                nullable=False,
                unique=True,
            ),
            sa.Column("token_hash", sa.String(128), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_password_reset_authorizations_user_id", "password_reset_authorizations", ["user_id"])
        op.create_index("ix_password_reset_authorizations_token_hash", "password_reset_authorizations", ["token_hash"], unique=True)

    # 4. Safe historical plaintext hygiene: purge plaintext bodies of already-finished legacy
    # verification emails (`account_verification`, `verification_reminder`) without deleting audit rows.
    if "email_delivery_outbox" in existing_tables:
        op.execute(
            sa.text(
                "UPDATE email_delivery_outbox "
                "SET html_body = '', text_body = '', payload_purged_at = CURRENT_TIMESTAMP "
                "WHERE template_name IN ('account_verification', 'verification_reminder') "
                "AND status IN ('sent', 'delivered', 'expired', 'failed', 'bounced', 'complained') "
                "AND (html_body <> '' OR text_body <> '')"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "password_reset_authorizations" in existing_tables:
        op.drop_table("password_reset_authorizations")
    if "email_otp_challenges" in existing_tables:
        op.drop_table("email_otp_challenges")
    if "email_delivery_outbox" in existing_tables:
        existing_indexes = {ix["name"] for ix in inspector.get_indexes("email_delivery_outbox")}
        if "ix_email_outbox_claim" in existing_indexes:
            op.drop_index("ix_email_outbox_claim", table_name="email_delivery_outbox")
        existing_cols = {c["name"] for c in inspector.get_columns("email_delivery_outbox")}
        for col_name in (
            "claim_expires_at",
            "claimed_by",
            "expires_at",
            "payload_purged_at",
            "encryption_key_version",
            "encrypted_payload",
            "is_sensitive",
        ):
            if col_name in existing_cols:
                op.drop_column("email_delivery_outbox", col_name)
