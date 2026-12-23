"""
Add cluster-wide Distributed Virtual Switches (vDS), Port Groups, and host sync states.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0030"
down_revision = "0029"


def upgrade() -> None:
    """
    Create ``distributed_switches``, ``distributed_port_groups``, and ``distributed_switch_host_states``.
    """
    op.create_table(
        "distributed_switches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("switch_type", sa.String(), server_default="bridge", nullable=False),
        sa.Column("bridge_name", sa.String(), nullable=False),
        sa.Column("uplink_bond", sa.String(), nullable=True),
        sa.Column("mtu", sa.Integer(), server_default="1500", nullable=False),
        sa.Column("promiscuous_mode", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("forged_transmits", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("mac_changes", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("cluster_id", "name", name="uq_distributed_switches_cluster_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        sa.CheckConstraint("switch_type IN ('bridge', 'openvswitch', 'isolated', 'nat')", name="switch_type_known"),
        sa.CheckConstraint("mtu BETWEEN 576 AND 9216", name="mtu_range"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
    )
    op.create_index("ix_distributed_switches_cluster", "distributed_switches", ["cluster_id"])

    op.create_table(
        "distributed_port_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("switch_id", sa.Uuid(), sa.ForeignKey("distributed_switches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("vlan_mode", sa.String(), server_default="none", nullable=False),
        sa.Column("vlan_id", sa.Integer(), nullable=True),
        sa.Column("trunk_vlans", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("native_vlan_id", sa.Integer(), nullable=True),
        sa.Column("ingress_avg_kbps", sa.Integer(), nullable=True),
        sa.Column("ingress_peak_kbps", sa.Integer(), nullable=True),
        sa.Column("ingress_burst_kib", sa.Integer(), nullable=True),
        sa.Column("egress_avg_kbps", sa.Integer(), nullable=True),
        sa.Column("egress_peak_kbps", sa.Integer(), nullable=True),
        sa.Column("egress_burst_kib", sa.Integer(), nullable=True),
        sa.Column("trust_guest_rx_filters", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("switch_id", "name", name="uq_distributed_port_groups_switch_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        sa.CheckConstraint("vlan_mode IN ('none', 'access', 'trunk')", name="vlan_mode_known"),
        sa.CheckConstraint("vlan_id IS NULL OR vlan_id BETWEEN 1 AND 4094", name="vlan_range"),
        sa.CheckConstraint("native_vlan_id IS NULL OR native_vlan_id BETWEEN 1 AND 4094", name="native_vlan_range"),
    )
    op.create_index("ix_distributed_port_groups_switch", "distributed_port_groups", ["switch_id"])

    op.create_table(
        "distributed_switch_host_states",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("switch_id", sa.Uuid(), sa.ForeignKey("distributed_switches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("libvirt_network_uuid", sa.Uuid(), nullable=True),
        sa.Column("reconciled_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(), server_default="PENDING", nullable=False),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("switch_id", "node_id", name="uq_dvs_host_states_switch_node"),
        sa.CheckConstraint("status IN ('PENDING', 'SYNCED', 'FAILED')", name="status_known"),
    )
    op.create_index("ix_dvs_host_states_switch", "distributed_switch_host_states", ["switch_id"])


def downgrade() -> None:
    """
    Drop distributed virtual switch tables.
    """
    op.drop_table("distributed_switch_host_states")
    op.drop_table("distributed_port_groups")
    op.drop_table("distributed_switches")
