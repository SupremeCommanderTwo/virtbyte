"""
Add local account credentials and extended profile fields on ``identity_users``.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"


def upgrade() -> None:
    """
    Extend ``identity_users`` with username, password hash, and profile metadata.
    """
    op.add_column("identity_users", sa.Column("username", sa.String(), nullable=True))
    op.add_column("identity_users", sa.Column("email", sa.String(), nullable=True))
    op.add_column("identity_users", sa.Column("full_name", sa.String(), nullable=True))
    op.add_column("identity_users", sa.Column("job_title", sa.String(), nullable=True))

    op.add_column("identity_users", sa.Column("avatar_url", sa.String(), nullable=True))
    op.add_column("identity_users", sa.Column("bio", sa.String(), nullable=True))
    op.add_column("identity_users", sa.Column("timezone", sa.String(), nullable=False, server_default="UTC"))
    op.add_column("identity_users", sa.Column("password_hash", sa.String(), nullable=True))
    op.create_index(
        "uq_identity_users_lower_username",
        "identity_users",
        [sa.text("lower(username)")],
        unique=True,
        postgresql_where=sa.text("username IS NOT NULL"),
    )


def downgrade() -> None:
    """
    Remove local user account columns from ``identity_users``.
    """
    op.drop_index("uq_identity_users_lower_username", table_name="identity_users")
    op.drop_column("identity_users", "password_hash")
    op.drop_column("identity_users", "timezone")
    op.drop_column("identity_users", "bio")

    op.drop_column("identity_users", "avatar_url")
    op.drop_column("identity_users", "job_title")
    op.drop_column("identity_users", "full_name")
    op.drop_column("identity_users", "email")
    op.drop_column("identity_users", "username")
