"""
Online VM operations, host patch orchestration, live snapshots and serial/SPICE console sessions.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015"
down_revision = "0014"

PREVIOUS_KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure',"
    " 'delete', 'cleanup', 'snapshot_create', 'snapshot_revert', 'snapshot_delete',"
    " 'backup_create', 'backup_restore', 'backup_delete', 'disk_move', 'ova_export'"
)
NEXT_KINDS = f"{PREVIOUS_KINDS}, 'hot_plug_cpu_mem', 'hot_plug_device', 'disk_resize', 'vm_clone'"


def upgrade() -> None:
    """
    Extend operation tasks, console sessions and snapshots and add host patch runs.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({NEXT_KINDS})")

    op.add_column("console_sessions", sa.Column("protocol", sa.String(), server_default="vnc", nullable=False))
    op.create_check_constraint("protocol_known", "console_sessions", "protocol IN ('vnc', 'spice', 'serial')")

    op.add_column("vm_snapshots", sa.Column("live", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("vm_snapshots", sa.Column("include_memory", sa.Boolean(), server_default="false", nullable=False))

    _create_host_patch_runs()


def downgrade() -> None:
    """
    Remove Slice 19, 25 and 26 schema additions.
    """
    op.drop_index("ix_host_patch_runs_node", table_name="host_patch_runs")
    op.drop_table("host_patch_runs")

    op.drop_column("vm_snapshots", "include_memory")
    op.drop_column("vm_snapshots", "live")

    op.drop_constraint("ck_console_sessions_protocol_known", "console_sessions")
    op.drop_column("console_sessions", "protocol")

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({PREVIOUS_KINDS})")


def _create_host_patch_runs() -> None:
    """
    Create the ``host_patch_runs`` table.
    """
    op.create_table(
        "host_patch_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("security_only", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("reboot_required", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("packages", JSONB(), server_default="[]", nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("action IN ('check', 'apply')", name="action_known"),
        sa.CheckConstraint("state IN ('SUCCEEDED', 'FAILED')", name="state_known"),
    )
    op.create_index("ix_host_patch_runs_node", "host_patch_runs", ["node_id", "created_at"])
