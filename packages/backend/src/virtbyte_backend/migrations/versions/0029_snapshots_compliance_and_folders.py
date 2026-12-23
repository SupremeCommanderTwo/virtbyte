"""
Add snapshot parent/current pointers, cluster host compliance profiles, remediation runs, and inventory folders.

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0029"
down_revision = "0028"


def upgrade() -> None:
    """
    Extend ``vm_snapshots`` for parent/current tree tracking and add compliance/folder tables.
    """
    op.add_column(
        "vm_snapshots",
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("vm_snapshots.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "vm_snapshots",
        sa.Column("is_current", sa.Boolean(), server_default="false", nullable=False),
    )

    op.create_table(
        "host_compliance_profiles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("require_kvm", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("required_pools", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("required_networks", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("required_capabilities", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("max_pending_security_patches", sa.Integer(), server_default="0", nullable=False),
        sa.Column("auto_evacuate", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("cluster_id", name="uq_host_compliance_profiles_cluster"),
        sa.CheckConstraint(
            "max_pending_security_patches >= 0", name="ck_host_compliance_profiles_max_sec_patches_nonneg"
        ),
    )

    op.create_table(
        "host_remediation_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor", sa.String(256), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("nodes_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("nodes_remediated", sa.Integer(), server_default="0", nullable=False),
        sa.Column("nodes_failed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("results", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')", name="ck_host_remediation_runs_status_known"
        ),
    )
    op.create_index("ix_host_remediation_runs_cluster", "host_remediation_runs", ["cluster_id", "created_at"])

    op.create_table(
        "inventory_folders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("inventory_folders.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(24), server_default="mixed", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('vm', 'template', 'mixed')", name="ck_inventory_folders_kind_known"),
    )
    op.create_index(
        "uq_inventory_folders_root_name",
        "inventory_folders",
        ["project_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("parent_id IS NULL"),
    )
    op.create_index(
        "uq_inventory_folders_child_name",
        "inventory_folders",
        ["project_id", "parent_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("parent_id IS NOT NULL"),
    )

    op.create_table(
        "folder_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("folder_id", sa.Uuid(), sa.ForeignKey("inventory_folders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_kind", sa.String(24), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "resource_kind", "resource_id", name="uq_folder_items_resource"),
        sa.CheckConstraint("resource_kind IN ('vm', 'template', 'vapp')", name="ck_folder_items_resource_kind_known"),
    )
    op.create_index("ix_folder_items_folder", "folder_items", ["folder_id"])


def downgrade() -> None:
    """
    Revert snapshot tree columns and drop compliance/folder tables.
    """
    op.drop_index("ix_folder_items_folder", table_name="folder_items")
    op.drop_table("folder_items")

    op.drop_index("uq_inventory_folders_child_name", table_name="inventory_folders")
    op.drop_index("uq_inventory_folders_root_name", table_name="inventory_folders")
    op.drop_table("inventory_folders")

    op.drop_index("ix_host_remediation_runs_cluster", table_name="host_remediation_runs")
    op.drop_table("host_remediation_runs")
    op.drop_table("host_compliance_profiles")

    op.drop_column("vm_snapshots", "is_current")
    op.drop_column("vm_snapshots", "parent_id")
