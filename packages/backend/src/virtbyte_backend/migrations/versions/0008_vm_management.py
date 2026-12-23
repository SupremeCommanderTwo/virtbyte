"""
Force-stop, configuration, deletion tombstones and retained-disk states.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"

KINDS = "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure', 'delete', 'cleanup'"
OLD_KINDS = "'claim', 'start', 'shutdown', 'provision'"
STATES = "'RESERVED', 'READY', 'RECOVERY_REQUIRED', 'RETAINED', 'RELEASED'"
OLD_STATES = "'RESERVED', 'READY', 'RECOVERY_REQUIRED'"


def upgrade() -> None:
    """
    Add the columns and widen the kind and state checks.
    """
    op.add_column("managed_vms", sa.Column("display_name", sa.String()))
    op.add_column("managed_vms", sa.Column("hardware", postgresql.JSONB(), nullable=False, server_default="{}"))
    op.add_column("managed_vms", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    _checks(KINDS, STATES)


def downgrade() -> None:
    """
    Remove the columns; tombstoned VMs and new kinds must be gone first.
    """
    _checks(OLD_KINDS, OLD_STATES)
    op.drop_column("managed_vms", "deleted_at")
    op.drop_column("managed_vms", "hardware")
    op.drop_column("managed_vms", "display_name")


def _checks(kinds: str, states: str) -> None:
    """
    Replace the task kind and disk state checks.

    :param kinds: the SQL list of allowed task kinds.
    :param states: the SQL list of allowed disk states.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({kinds})")
    op.drop_constraint("ck_virtual_disks_state_known", "virtual_disks")
    op.create_check_constraint("state_known", "virtual_disks", f"state IN ({states})")
