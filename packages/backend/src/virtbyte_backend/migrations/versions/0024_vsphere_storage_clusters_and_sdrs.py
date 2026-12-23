"""
Add disk QoS/policy binding columns, datastore clusters, SDRS members, storage affinity rules, and SDRS recommendations.

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024"
down_revision = "0023"


def upgrade() -> None:
    """
    Create datastore cluster, SDRS, and disk QoS/policy compliance schema extensions.
    """
    op.add_column("virtual_disks", sa.Column("storage_policy_id", sa.Uuid(), nullable=True))
    op.add_column("virtual_disks", sa.Column("read_iops_sec", sa.Integer(), nullable=True))
    op.add_column("virtual_disks", sa.Column("write_iops_sec", sa.Integer(), nullable=True))

    op.add_column("virtual_disks", sa.Column("read_bytes_sec", sa.BigInteger(), nullable=True))
    op.add_column("virtual_disks", sa.Column("write_bytes_sec", sa.BigInteger(), nullable=True))
    op.add_column(
        "virtual_disks",
        sa.Column("thin_provisioned", sa.Boolean(), server_default="true", nullable=False),
    )
    op.create_foreign_key(
        None,
        "virtual_disks",
        "storage_policies",
        ["storage_policy_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "datastore_clusters",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("sdrs_enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("sdrs_mode", sa.String(), server_default="manual", nullable=False),
        sa.Column("space_utilization_threshold_pct", sa.Integer(), server_default="80", nullable=False),
        sa.Column("max_imbalance_pct", sa.Integer(), server_default="15", nullable=False),
        sa.Column(
            "default_policy_id",
            sa.Uuid(),
            sa.ForeignKey("storage_policies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("name", name="uq_datastore_clusters_name"),
        sa.CheckConstraint("sdrs_mode IN ('manual', 'automated')", name="sdrs_mode_known"),
        sa.CheckConstraint("space_utilization_threshold_pct BETWEEN 50 AND 99", name="util_threshold_bounds"),
        sa.CheckConstraint("max_imbalance_pct BETWEEN 1 AND 50", name="imbalance_bounds"),
    )

    op.create_table(
        "datastore_cluster_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "datastore_cluster_id",
            sa.Uuid(),
            sa.ForeignKey("datastore_clusters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("pool_id", sa.Uuid(), sa.ForeignKey("storage_pools.id", ondelete="CASCADE"), nullable=False),
        sa.Column("maintenance_mode", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("weight", sa.Integer(), server_default="100", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("datastore_cluster_id", "pool_id", name="uq_dc_members_cluster_pool"),
    )

    op.create_table(
        "storage_affinity_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "datastore_cluster_id",
            sa.Uuid(),
            sa.ForeignKey("datastore_clusters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("rule_type", sa.String(), nullable=False),
        sa.Column("vm_ids", JSONB, server_default="[]", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("datastore_cluster_id", "name", name="uq_storage_affinity_name"),
        sa.CheckConstraint("rule_type IN ('vmdk_anti_affinity', 'vm_anti_affinity')", name="rule_type_known"),
    )

    op.create_table(
        "sdrs_recommendations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "datastore_cluster_id",
            sa.Uuid(),
            sa.ForeignKey("datastore_clusters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("disk_id", sa.Uuid(), sa.ForeignKey("virtual_disks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("source_pool_id", sa.Uuid(), sa.ForeignKey("storage_pools.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_pool_id", sa.Uuid(), sa.ForeignKey("storage_pools.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("source_util_pct", sa.Float(), nullable=False),
        sa.Column("target_util_pct", sa.Float(), nullable=False),
        sa.Column("status", sa.String(), server_default="PENDING", nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('PENDING', 'APPLIED', 'DISMISSED')", name="status_known"),
    )
    op.create_index("ix_sdrs_recommendations_dc", "sdrs_recommendations", ["datastore_cluster_id", "status"])


def downgrade() -> None:
    """
    Drop datastore cluster, SDRS, and disk QoS/policy compliance schema extensions.
    """
    op.drop_index("ix_sdrs_recommendations_dc", table_name="sdrs_recommendations")
    op.drop_table("sdrs_recommendations")
    op.drop_table("storage_affinity_rules")
    op.drop_table("datastore_cluster_members")
    op.drop_table("datastore_clusters")

    op.drop_constraint("fk_virtual_disks_storage_policy_id_storage_policies", "virtual_disks", type_="foreignkey")
    op.drop_column("virtual_disks", "thin_provisioned")
    op.drop_column("virtual_disks", "write_bytes_sec")
    op.drop_column("virtual_disks", "read_bytes_sec")

    op.drop_column("virtual_disks", "write_iops_sec")
    op.drop_column("virtual_disks", "read_iops_sec")
    op.drop_column("virtual_disks", "storage_policy_id")
