"""Baseline migration state after 2026-02-27 dump restore.

Revision ID: 20260303_0001
Revises:
Create Date: 2026-03-03 12:50:00
"""
from __future__ import annotations


# revision identifiers, used by Alembic.
revision = "20260303_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op baseline.

    Teaching note:
    - Existing databases restored from the 2026-02-27 snapshot should be
      stamped to this revision so future migrations run in-order.
    """


def downgrade() -> None:
    """No-op baseline downgrade."""
