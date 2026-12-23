"""
Add optional HMAC webhook signing secret and cooldown deduplication window to alarm rules.

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"


def upgrade() -> None:
    """
    Add ``webhook_secret`` and ``cooldown_seconds`` columns to ``alarm_rules``.
    """
    op.add_column("alarm_rules", sa.Column("webhook_secret", sa.String(), nullable=True))
    op.add_column(
        "alarm_rules",
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    """
    Remove ``webhook_secret`` and ``cooldown_seconds`` from ``alarm_rules``.
    """
    op.drop_column("alarm_rules", "cooldown_seconds")
    op.drop_column("alarm_rules", "webhook_secret")
