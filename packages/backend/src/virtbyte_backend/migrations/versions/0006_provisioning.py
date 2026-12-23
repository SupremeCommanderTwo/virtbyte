"""
Networks, virtual disks, network ports and provisioning columns.

Revision ID: 0006
Revises: 0005

Differences from the Rust schema: the backend pushes the PROVISION command, so there
is no agent session; shared-storage identity tables stay out until Ceph is ported.
"""

from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    """
    Create the tables and extend the compute tables.
    """
    op.create_table(
        "networks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("network_uuid", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("bridge", sa.String()),
        sa.Column("forward_mode", sa.String()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("node_id", "network_uuid", name="uq_networks_network"),
    )

    op.add_column("managed_vms", sa.Column("image_version_id", sa.Uuid()))
    op.add_column("managed_vms", sa.Column("origin", sa.String(), nullable=False, server_default="adopted"))
    op.create_check_constraint("origin_known", "managed_vms", "origin IN ('adopted', 'provisioned')")
    op.create_foreign_key(
        "fk_managed_vms_project_id_image_versions",
        "managed_vms",
        "image_versions",
        ["project_id", "image_version_id"],
        ["project_id", "id"],
    )

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", "kind IN ('claim', 'start', 'shutdown', 'provision')")
    _create_disks_and_ports()


def downgrade() -> None:
    """
    Undo the revision.
    """
    op.drop_table("network_ports")
    op.drop_table("virtual_disks")

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", "kind IN ('claim', 'start', 'shutdown')")

    op.drop_constraint("fk_managed_vms_project_id_image_versions", "managed_vms")
    op.drop_constraint("ck_managed_vms_origin_known", "managed_vms")
    op.drop_column("managed_vms", "origin")
    op.drop_column("managed_vms", "image_version_id")
    op.drop_table("networks")


def _created() -> sa.Column[datetime]:
    """
    Return the ``created_at`` column.
    """
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")
    )


def _create_disks_and_ports() -> None:
    """
    Create ``virtual_disks`` and ``network_ports``.
    """
    op.create_table(
        "virtual_disks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("pool_id", sa.Uuid(), sa.ForeignKey("storage_pools.id"), nullable=False),
        sa.Column("volume_name", sa.String(), nullable=False),
        sa.Column("capacity_bytes", sa.BigInteger(), nullable=False),
        sa.Column("image_version_id", sa.Uuid()),
        sa.Column("state", sa.String(), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.ForeignKeyConstraint(["project_id", "image_version_id"], ["image_versions.project_id", "image_versions.id"]),
        sa.UniqueConstraint("vm_id", name="uq_virtual_disks_vm"),
        sa.CheckConstraint("capacity_bytes > 0", name="capacity_positive"),
        sa.CheckConstraint("state IN ('RESERVED', 'READY', 'RECOVERY_REQUIRED')", name="state_known"),
    )
    op.create_index("ix_virtual_disks_project", "virtual_disks", ["project_id", "id"])
    op.create_index("ix_virtual_disks_pool", "virtual_disks", ["pool_id"])

    op.create_table(
        "network_ports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("network_id", sa.Uuid(), sa.ForeignKey("networks.id"), nullable=False),
        sa.Column("mac", sa.String(), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.UniqueConstraint("mac", name="uq_network_ports_mac"),
    )
    op.create_index("ix_network_ports_vm", "network_ports", ["vm_id"])
    op.create_index("ix_network_ports_network", "network_ports", ["network_id"])
