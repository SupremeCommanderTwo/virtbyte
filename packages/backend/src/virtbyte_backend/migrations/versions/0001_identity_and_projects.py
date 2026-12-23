"""
Projects, users, memberships, browser sessions, OIDC logins and identity events.

Revision ID: 0001
Revises:
"""

from uuid import UUID

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None

DEFAULT_PROJECT_ID = "01900000-0000-7000-8000-000000000002"


def upgrade() -> None:
    """
    Create the identity and project tables and the default project.
    """
    _create_projects()
    _create_users_and_memberships()
    _create_sessions()
    _create_events()


def downgrade() -> None:
    """
    Drop every table of this revision.
    """
    for table in (
        "identity_events",
        "oidc_logins",
        "browser_sessions",
        "project_memberships",
        "identity_users",
        "projects",
    ):
        op.drop_table(table)


def _create_projects() -> None:
    """
    Create ``projects`` and seed the default project.
    """
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("max_vms", sa.BigInteger(), nullable=False, server_default="100"),
        sa.Column("max_vcpus", sa.BigInteger(), nullable=False, server_default="1024"),
        sa.Column("max_memory_bytes", sa.BigInteger(), nullable=False, server_default=str(1 << 40)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("max_vms >= 0", name="max_vms_non_negative"),
        sa.CheckConstraint("max_vcpus >= 0", name="max_vcpus_non_negative"),
        sa.CheckConstraint("max_memory_bytes >= 0", name="max_memory_non_negative"),
    )
    op.create_index("uq_projects_lower_name", "projects", [sa.text("lower(name)")], unique=True)
    op.execute(
        sa.text("INSERT INTO projects (id, name) VALUES (:id, 'Default')").bindparams(
            sa.bindparam("id", UUID(DEFAULT_PROJECT_ID), type_=sa.Uuid())
        )
    )


def _create_users_and_memberships() -> None:
    """
    Create ``identity_users`` and ``project_memberships``.
    """
    op.create_table(
        "identity_users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("platform_admin", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.UniqueConstraint("issuer", "subject"),
    )
    op.create_table(
        "project_memberships",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("identity_users.id"), primary_key=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.CheckConstraint("role IN ('project-admin', 'operator', 'viewer')", name="role_known"),
    )


def _create_sessions() -> None:
    """
    Create ``browser_sessions`` and ``oidc_logins``.
    """
    op.create_table(
        "browser_sessions",
        sa.Column("token_hash", sa.LargeBinary(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("identity_users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("octet_length(token_hash) = 32", name="hash_size"),
    )
    op.create_index("ix_browser_sessions_expiry", "browser_sessions", ["expires_at"])
    op.create_table(
        "oidc_logins",
        sa.Column("state_hash", sa.LargeBinary(), primary_key=True),
        sa.Column("browser_hash", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("pkce_verifier", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("octet_length(state_hash) = 32", name="state_size"),
        sa.CheckConstraint("octet_length(browser_hash) = 32", name="browser_size"),
    )
    op.create_index("ix_oidc_logins_expiry", "oidc_logins", ["expires_at"])


def _create_events() -> None:
    """
    Create ``identity_events``.
    """
    op.create_table(
        "identity_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("identity_users.id")),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id")),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
    )
