"""
Template hardware defaults, multi-NIC port slots, and retained-disk reattachment ledger.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"

ATTACHMENT_STATES = "'RESERVED', 'ATTACHED', 'DETACHED', 'RECOVERY_REQUIRED'"
ACTIVE_ATTACHMENTS = "'RESERVED', 'ATTACHED', 'RECOVERY_REQUIRED'"


def upgrade() -> None:
    """
    Add template hardware, multi-NIC slots, and retained-disk ownership and receipt tables.
    """
    op.add_column("vm_templates", sa.Column("hardware", postgresql.JSONB(), nullable=False, server_default="{}"))

    op.add_column("network_ports", sa.Column("slot", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint("slot_non_negative", "network_ports", "slot >= 0")
    op.create_unique_constraint("uq_network_ports_slot", "network_ports", ["vm_id", "slot"])

    op.add_column("virtual_disks", sa.Column("origin_vm_id", sa.Uuid(), nullable=True))
    op.execute("UPDATE virtual_disks SET origin_vm_id = vm_id")
    op.alter_column("virtual_disks", "origin_vm_id", nullable=False)
    op.add_column("virtual_disks", sa.Column("attachment_epoch", sa.Integer(), nullable=False, server_default="1"))

    op.create_check_constraint("epoch_positive", "virtual_disks", "attachment_epoch >= 1")
    op.create_foreign_key(
        "fk_virtual_disks_origin_vm",
        "virtual_disks",
        "managed_vms",
        ["project_id", "origin_vm_id"],
        ["project_id", "id"],
    )

    _create_fences_table()
    _create_attachments_table()
    _create_receipts_table()


def downgrade() -> None:
    """
    Revert Slice 11 and Slice 12 schema additions.
    """
    op.drop_table("retention_receipts")
    op.drop_index("uq_disk_attachments_active_disk", table_name="disk_attachments")
    op.drop_table("disk_attachments")
    op.drop_table("retained_disk_fences")

    op.drop_constraint("fk_virtual_disks_origin_vm", "virtual_disks")
    op.drop_constraint("ck_virtual_disks_epoch_positive", "virtual_disks")
    op.drop_column("virtual_disks", "attachment_epoch")
    op.drop_column("virtual_disks", "origin_vm_id")

    op.drop_constraint("uq_network_ports_slot", "network_ports")
    op.drop_constraint("ck_network_ports_slot_non_negative", "network_ports")
    op.drop_column("network_ports", "slot")

    op.drop_column("vm_templates", "hardware")


def _create_fences_table() -> None:
    """
    Create ``retained_disk_fences`` retiring source-VM whole-set cleanup once a disk is reused.
    """
    op.create_table(
        "retained_disk_fences",
        sa.Column("source_vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id"), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("fenced_by_vm_id", sa.Uuid(), nullable=False),
        sa.Column("disk_id", sa.Uuid(), sa.ForeignKey("virtual_disks.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")
        ),
    )


def _create_attachments_table() -> None:
    """
    Create ``disk_attachments`` tracking reattachment epochs and active exclusive ownership.
    """
    op.create_table(
        "disk_attachments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("disk_id", sa.Uuid(), sa.ForeignKey("virtual_disks.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column("pool_id", sa.Uuid(), sa.ForeignKey("storage_pools.id"), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")
        ),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.UniqueConstraint("disk_id", "epoch", name="uq_disk_attachments_epoch"),
        sa.CheckConstraint("epoch >= 1", name="epoch_positive"),
        sa.CheckConstraint("slot >= 1", name="slot_positive"),
        sa.CheckConstraint(f"state IN ({ATTACHMENT_STATES})", name="state_known"),
    )

    op.create_index(
        "uq_disk_attachments_active_disk",
        "disk_attachments",
        ["disk_id"],
        unique=True,
        postgresql_where=sa.text(f"state IN ({ACTIVE_ATTACHMENTS})"),
    )


def _create_receipts_table() -> None:
    """
    Create ``retention_receipts`` recording verified retained volumes at deletion settlement.
    """
    op.create_table(
        "retention_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("operation_tasks.id"), nullable=False),
        sa.Column("disk_id", sa.Uuid(), sa.ForeignKey("virtual_disks.id"), nullable=False),
        sa.Column("capacity_bytes", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")
        ),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.UniqueConstraint("task_id", "disk_id", name="uq_retention_receipts_task_disk"),
    )
