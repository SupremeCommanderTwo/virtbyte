"""
Backups, backup schedules, virtual networks, IPAM allocations and security groups.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013"
down_revision = "0012"

PREVIOUS_KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure',"
    " 'delete', 'cleanup', 'snapshot_create', 'snapshot_revert', 'snapshot_delete'"
)
NEXT_KINDS = f"{PREVIOUS_KINDS}, 'backup_create', 'backup_restore', 'backup_delete'"


def upgrade() -> None:
    """
    Create backup and networking tables and extend operation_tasks kinds.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({NEXT_KINDS})")

    _create_backup_tables()
    _create_networking_tables()


def downgrade() -> None:
    """
    Remove networking and backup tables and restore operation_tasks kind constraint.
    """
    op.drop_table("security_groups")
    op.drop_index("ix_ip_allocations_project", table_name="ip_allocations")
    op.drop_table("ip_allocations")
    op.drop_table("virtual_networks")

    op.drop_index("ix_vm_backups_vm", table_name="vm_backups")
    op.drop_table("vm_backups")
    op.drop_index("ix_backup_schedules_due", table_name="backup_schedules")
    op.drop_table("backup_schedules")

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({PREVIOUS_KINDS})")


def _create_backup_tables() -> None:
    """
    Create ``backup_schedules`` and ``vm_backups``.
    """
    op.create_table(
        "backup_schedules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("cron_expr", sa.String(), nullable=False),
        sa.Column("retention_count", sa.Integer(), server_default="7", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.CheckConstraint("retention_count BETWEEN 1 AND 100", name="retention_range"),
    )
    op.create_index("ix_backup_schedules_due", "backup_schedules", ["enabled", "next_run_at"])

    op.create_table(
        "vm_backups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column(
            "schedule_id",
            sa.Uuid(),
            sa.ForeignKey("backup_schedules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("checksums", JSONB(), server_default="{}", nullable=False),
        sa.Column("disks", JSONB(), server_default="[]", nullable=False),
        sa.Column("config", JSONB(), server_default="{}", nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.UniqueConstraint("vm_id", "name", name="uq_vm_backups_name"),
        sa.CheckConstraint("state IN ('QUEUED', 'READY', 'RESTORING', 'DELETING', 'FAILED')", name="state_known"),
    )
    op.create_index("ix_vm_backups_vm", "vm_backups", ["vm_id", "id"])


def _create_networking_tables() -> None:
    """
    Create ``virtual_networks``, ``ip_allocations`` and ``security_groups``.
    """
    op.create_table(
        "virtual_networks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("libvirt_uuid", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("forward_mode", sa.String(), nullable=False),
        sa.Column("bridge_name", sa.String(), nullable=True),
        sa.Column("vlan_id", sa.Integer(), nullable=True),
        sa.Column("cidr", sa.String(), nullable=True),
        sa.Column("gateway_ip", sa.String(), nullable=True),
        sa.Column("dhcp_start", sa.String(), nullable=True),
        sa.Column("dhcp_end", sa.String(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("node_id", "name", name="uq_virtual_networks_node_name"),
        sa.CheckConstraint("forward_mode IN ('nat', 'isolated', 'bridge', 'route', 'open')", name="forward_mode_known"),
        sa.CheckConstraint("vlan_id IS NULL OR vlan_id BETWEEN 1 AND 4094", name="vlan_range"),
        sa.CheckConstraint("state IN ('ACTIVE', 'INACTIVE', 'FAILED')", name="state_known"),
    )

    op.create_table(
        "ip_allocations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "virtual_network_id",
            sa.Uuid(),
            sa.ForeignKey("virtual_networks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=True),
        sa.Column("ip_address", sa.String(), nullable=False),
        sa.Column("mac", sa.String(), nullable=True),
        sa.Column("is_floating", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("bound_vm_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("virtual_network_id", "ip_address", name="uq_ip_allocations_network_ip"),
    )
    op.create_index("ix_ip_allocations_project", "ip_allocations", ["project_id", "id"])

    op.create_table(
        "security_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("rules", JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_security_groups_project_name"),
    )
