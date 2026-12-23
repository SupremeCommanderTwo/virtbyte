"""
Discovered VMs and infrastructure events.

Revision ID: 0003
Revises: 0002

The Rust schema kept the VM list only inside the node's latest report. Here it is
a table, so the API can filter and page across clusters, and every change of the
list is recorded as an event.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    """
    Create ``discovered_vms`` and ``infrastructure_events``.
    """
    op.create_table(
        "discovered_vms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("domain_uuid", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("vcpus", sa.BigInteger(), nullable=False),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state_changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("node_id", "domain_uuid", name="uq_discovered_vms_domain"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 512", name="name_length"),
        sa.CheckConstraint("vcpus >= 0 AND memory_bytes >= 0", name="size_non_negative"),
    )
    op.create_index("ix_discovered_vms_state", "discovered_vms", ["state"])

    op.create_table(
        "infrastructure_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("domain_uuid", sa.Uuid()),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_infrastructure_events_node", "infrastructure_events", ["node_id", "id"])


def downgrade() -> None:
    """
    Drop both tables.
    """
    op.drop_table("infrastructure_events")
    op.drop_table("discovered_vms")
