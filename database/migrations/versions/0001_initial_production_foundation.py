"""Initial production foundation schema baseline.

Revision ID: 0001_initial_production_foundation
Revises:
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
from database.models import Base

revision = "0001_initial_production_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
