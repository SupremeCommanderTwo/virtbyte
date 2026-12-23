"""
Offline VM snapshots.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"

KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure', "
    "'delete', 'cleanup', 'snapshot_create', 'snapshot_revert', 'snapshot_delete'"
)
OLD_KINDS = "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure', 'delete', 'cleanup'"


def upgrade() -> None:
    """
    Create ``vm_snapshots`` and allow the snapshot task kinds.
    """
    op.create_table(
        "vm_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")
        ),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("state IN ('CREATING', 'READY', 'FAILED', 'DELETING')", name="state_known"),
    )
    op.create_index("uq_vm_snapshots_name", "vm_snapshots", ["vm_id", sa.text("lower(name)")], unique=True)
    op.create_index("ix_vm_snapshots_vm", "vm_snapshots", ["vm_id", "id"])
    _kinds(KINDS)


def downgrade() -> None:
    """
    Drop ``vm_snapshots``; snapshot tasks must be gone first.
    """
    op.drop_table("vm_snapshots")
    _kinds(OLD_KINDS)


def _kinds(kinds: str) -> None:
    """
    Replace the task kind check.

    :param kinds: the SQL list of allowed task kinds.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({kinds})")
