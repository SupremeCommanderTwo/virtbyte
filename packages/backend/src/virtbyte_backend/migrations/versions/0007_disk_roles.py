"""
Disk roles: a VM has a root disk, optional data disks and optional seed media.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    """
    Add the role and slot columns and replace the one-disk-per-VM constraint.
    """
    op.add_column("virtual_disks", sa.Column("role", sa.String(), nullable=False, server_default="root"))
    op.add_column("virtual_disks", sa.Column("slot", sa.Integer(), nullable=False, server_default="0"))
    op.drop_constraint("uq_virtual_disks_vm", "virtual_disks")

    op.create_unique_constraint("uq_virtual_disks_slot", "virtual_disks", ["vm_id", "role", "slot"])
    op.create_check_constraint("role_known", "virtual_disks", "role IN ('root', 'cloud_init', 'data')")
    op.create_check_constraint("slot_non_negative", "virtual_disks", "slot >= 0")


def downgrade() -> None:
    """
    Restore the one-disk-per-VM constraint; extra disks must be removed first.
    """
    op.drop_constraint("ck_virtual_disks_slot_non_negative", "virtual_disks")
    op.drop_constraint("ck_virtual_disks_role_known", "virtual_disks")
    op.drop_constraint("uq_virtual_disks_slot", "virtual_disks")

    op.create_unique_constraint("uq_virtual_disks_vm", "virtual_disks", ["vm_id"])
    op.drop_column("virtual_disks", "slot")
    op.drop_column("virtual_disks", "role")
