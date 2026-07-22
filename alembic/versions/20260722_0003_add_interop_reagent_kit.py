"""Add first-class InterOp run reagent kit.

Revision ID: 20260722_0003
Revises: 20260303_0002
Create Date: 2026-07-22 00:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260722_0003"
down_revision = "20260303_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("interop_run_summary", sa.Column("reagent_kit", sa.String(length=200), nullable=True), schema="mdx")
    # Preserve any reagent values that were previously only carried in extras.
    op.execute(
        """
        UPDATE mdx.interop_run_summary
        SET reagent_kit = NULLIF(btrim(COALESCE(
            extras->>'reagent_kit',
            extras->>'reagent_kit_name',
            extras->>'Reagent Kit',
            extras->>'reagent'
        )), '')
        WHERE reagent_kit IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("interop_run_summary", "reagent_kit", schema="mdx")
