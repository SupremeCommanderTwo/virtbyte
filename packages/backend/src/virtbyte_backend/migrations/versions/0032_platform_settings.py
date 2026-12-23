"""
Add platform_settings table for runtime-configurable platform storage paths and options.

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"


def upgrade() -> None:
    """
    Create ``platform_settings`` key-value table.
    """
    op.create_table(
        "platform_settings",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column("value", sa.String(length=1024), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    """
    Drop ``platform_settings`` table.
    """
    op.drop_table("platform_settings")
