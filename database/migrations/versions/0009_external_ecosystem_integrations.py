"""Add external problem import tracking and actor-scoped integration connections.

Revision ID: 0009_external_ecosystem_integrations
Revises: 0008_email_verification_outbox
Create Date: 2026-12-17

Backward-compatible additive migration:
  - Adds `external_problem_imports` with unique (profile_id, platform, external_problem_id)
    constraint to prevent duplicate imports while preserving user-modified problems.
  - Adds `external_integration_connections` for actor-isolated OAuth/App connections
    (tokens kept server-side, never stored in problem records).
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0009_external_ecosystem_integrations"
down_revision = "0008_email_verification_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "external_problem_imports" not in existing_tables:
        op.create_table(
            "external_problem_imports",
            sa.Column("import_id", sa.String(64), primary_key=True),
            sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
            sa.Column("problem_id", sa.String(80), sa.ForeignKey("problems.problem_id"), nullable=False),
            sa.Column("platform", sa.String(40), nullable=False),
            sa.Column("external_problem_id", sa.String(160), nullable=False),
            sa.Column("original_url", sa.String(512), nullable=True),
            sa.Column("source_attribution", sa.String(255), nullable=False),
            sa.Column("contest_metadata", sa.JSON(), nullable=False),
            sa.Column("tags", sa.JSON(), nullable=False),
            sa.Column("difficulty", sa.String(64), nullable=True),
            sa.Column("import_fingerprint", sa.String(64), nullable=False),
            sa.Column("user_modified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "profile_id",
                "platform",
                "external_problem_id",
                name="uq_ext_import_profile_platform_id",
            ),
        )
        op.create_index("ix_external_problem_imports_profile_id", "external_problem_imports", ["profile_id"])
        op.create_index("ix_external_problem_imports_problem_id", "external_problem_imports", ["problem_id"])
        op.create_index("ix_external_problem_imports_platform", "external_problem_imports", ["platform"])
        op.create_index("ix_external_problem_imports_import_fingerprint", "external_problem_imports", ["import_fingerprint"])
        op.create_index(
            "ix_ext_import_profile_updated",
            "external_problem_imports",
            ["profile_id", "updated_at"],
        )

    if "external_integration_connections" not in existing_tables:
        op.create_table(
            "external_integration_connections",
            sa.Column("connection_id", sa.String(64), primary_key=True),
            sa.Column("profile_id", sa.String(64), sa.ForeignKey("profiles.profile_id"), nullable=False),
            sa.Column("provider", sa.String(40), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="disconnected"),
            sa.Column("external_account_id", sa.String(128), nullable=True),
            sa.Column("external_username", sa.String(128), nullable=True),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("encrypted_access_token", sa.Text(), nullable=True),
            sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "profile_id",
                "provider",
                name="uq_ext_conn_profile_provider",
            ),
        )
        op.create_index("ix_external_integration_connections_profile_id", "external_integration_connections", ["profile_id"])
        op.create_index("ix_external_integration_connections_provider", "external_integration_connections", ["provider"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "external_integration_connections" in existing_tables:
        op.drop_table("external_integration_connections")
    if "external_problem_imports" in existing_tables:
        op.drop_table("external_problem_imports")
