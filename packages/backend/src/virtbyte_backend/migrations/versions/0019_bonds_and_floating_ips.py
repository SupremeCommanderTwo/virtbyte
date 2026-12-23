"""
Host link bonds (Slice 20 completion).

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019"
down_revision = "0018"


def upgrade() -> None:
    """
    Create ``host_bonds`` table for libvirt link aggregation bonds.
    """
    op.create_table(
        "host_bonds",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("members", JSONB(), server_default="[]", nullable=False),
        sa.Column("mtu", sa.Integer(), nullable=True),
        sa.Column("miimon_ms", sa.Integer(), nullable=False),
        sa.Column("ipv4_cidr", sa.String(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("node_id", "name", name="uq_host_bonds_node_name"),
        sa.CheckConstraint(
            "mode IN ('balance-rr', 'active-backup', 'balance-xor', 'broadcast',"
            " '802.3ad', 'balance-tlb', 'balance-alb')",
            name="mode_known",
        ),
        sa.CheckConstraint("state IN ('ACTIVE', 'INACTIVE', 'FAILED')", name="state_known"),
    )


def downgrade() -> None:
    """
    Drop ``host_bonds`` table cleanly.
    """
    op.drop_table("host_bonds")
