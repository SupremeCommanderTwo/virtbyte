"""
Console sessions: temporary, hashed, single-use grants.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade() -> None:
    """
    Create ``console_sessions``.
    """
    op.create_table(
        "console_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("browser_hash", sa.LargeBinary(), nullable=False),
        sa.Column("ticket_hash", sa.LargeBinary(), nullable=False),
        sa.Column("backend_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("connect_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.CheckConstraint("state IN ('GRANTED', 'ACTIVE', 'CLOSED')", name="state_known"),
    )
    op.create_index(
        "ix_console_sessions_live",
        "console_sessions",
        ["node_id", "created_at"],
        postgresql_where=sa.text("state <> 'CLOSED'"),
    )


def downgrade() -> None:
    """
    Drop ``console_sessions``.
    """
    op.drop_table("console_sessions")
