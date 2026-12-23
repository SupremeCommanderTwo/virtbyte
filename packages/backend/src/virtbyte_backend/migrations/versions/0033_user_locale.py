"""
Add optional user interface locale column to identity_users.

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"


def upgrade() -> None:
    """
    Add nullable ``locale`` column and supported-locale check constraint to ``identity_users``.
    """
    op.add_column("identity_users", sa.Column("locale", sa.String(length=8), nullable=True))
    op.create_check_constraint(
        "ck_identity_users_locale_known",
        "identity_users",
        "locale IS NULL OR locale IN ('en', 'ru', 'de', 'es', 'zh')",
    )


def downgrade() -> None:
    """
    Remove ``locale`` column and check constraint from ``identity_users``.
    """
    op.drop_constraint("ck_identity_users_locale_known", "identity_users", type_="check")
    op.drop_column("identity_users", "locale")
