"""
Allow durable graceful and forced VM reboot tasks.

Revision ID: 0037
Revises: 0036
"""

from alembic import op

revision = "0037"
down_revision = "0036"

PREVIOUS_KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure', 'delete', 'cleanup',"
    " 'snapshot_create', 'snapshot_revert', 'snapshot_delete', 'backup_create', 'backup_restore',"
    " 'backup_delete', 'disk_move', 'ova_export', 'hot_plug_cpu_mem', 'hot_plug_device',"
    " 'disk_resize', 'vm_clone', 'live_migrate', 'ft_configure'"
)
NEXT_KINDS = f"{PREVIOUS_KINDS}, 'reboot', 'force_reboot'"


def upgrade() -> None:
    """
    Add both reboot command kinds to the durable task constraint.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({NEXT_KINDS})")


def downgrade() -> None:
    """
    Restore the earlier task kind constraint after reboot history has been removed.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({PREVIOUS_KINDS})")
