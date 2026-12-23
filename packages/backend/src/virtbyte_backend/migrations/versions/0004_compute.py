"""
Managed VMs, durable operation tasks, idempotency and compute events.

Revision ID: 0004
Revises: 0003

Differences from the Rust schema: the backend pushes commands to agents, so tasks
carry no agent session; ``requires_operator``, ``retry_of`` and ``recovery_reason``
are columns instead of later additions, ``generation`` is stored on the task, and
VMs have no observed-power columns (the inventory table already holds that).
"""

from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"

ACTIVE = "status IN ('PENDING', 'RUNNING', 'WAITING')"


def upgrade() -> None:
    """
    Create the compute tables.
    """
    op.add_column("nodes", sa.Column("capabilities", postgresql.JSONB(), nullable=False, server_default="[]"))
    _create_managed_vms()
    _create_tasks()
    _create_history()


def downgrade() -> None:
    """
    Drop the compute tables.
    """
    for table in ("compute_events", "compute_idempotency", "task_steps", "operation_tasks", "managed_vms"):
        op.drop_table(table)

    op.drop_column("nodes", "capabilities")


def _timestamp(name: str, *, default: bool = False) -> sa.Column[datetime]:
    """
    Return a timestamptz column.

    :param name: the column name.
    :param default: whether it defaults to the transaction time and is required.
    """
    if default:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

    return sa.Column(name, sa.DateTime(timezone=True))


def _create_managed_vms() -> None:
    """
    Create ``managed_vms``.
    """
    op.create_table(
        "managed_vms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("libvirt_uuid", sa.Uuid(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("vcpus", sa.BigInteger(), nullable=False),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column("desired_power", sa.String(), nullable=False, server_default="unchanged"),
        sa.Column("adopted", sa.Boolean(), nullable=False, server_default="false"),
        _timestamp("created_at", default=True),
        sa.UniqueConstraint("project_id", "id", name="uq_managed_vms_project_id"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 512", name="name_length"),
        sa.CheckConstraint("vcpus BETWEEN 1 AND 65536", name="vcpus_range"),
        sa.CheckConstraint("memory_bytes > 0", name="memory_positive"),
        sa.CheckConstraint("generation > 0", name="generation_positive"),
        sa.CheckConstraint("desired_power IN ('unchanged', 'running', 'stopped')", name="desired_power_known"),
    )
    op.create_index("ix_managed_vms_project", "managed_vms", ["project_id", "id"])


def _create_tasks() -> None:
    """
    Create ``operation_tasks`` and ``task_steps``.
    """
    op.create_table(
        "operation_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("command_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("command", postgresql.JSONB(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claim_epoch", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("worker_id", sa.String()),
        _timestamp("lease_until"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String()),
        sa.Column("requires_operator", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("retry_of", sa.Uuid(), sa.ForeignKey("operation_tasks.id")),
        sa.Column("recovery_reason", sa.String()),
        sa.Column("observed_state", sa.String()),
        _timestamp("created_at", default=True),
        _timestamp("updated_at", default=True),
        sa.UniqueConstraint("project_id", "id", name="uq_operation_tasks_project_id"),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.CheckConstraint("kind IN ('claim', 'start', 'shutdown')", name="kind_known"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'WAITING', 'SUCCEEDED', 'FAILED', 'SUPERSEDED')", name="status_known"
        ),
        sa.CheckConstraint("generation > 0 AND attempts >= 0", name="counters_valid"),
    )
    op.create_index(
        "uq_operation_tasks_active_vm", "operation_tasks", ["vm_id"], unique=True, postgresql_where=sa.text(ACTIVE)
    )
    op.create_index(
        "uq_operation_tasks_retry_of",
        "operation_tasks",
        ["retry_of"],
        unique=True,
        postgresql_where=sa.text("retry_of IS NOT NULL"),
    )
    op.create_index(
        "ix_operation_tasks_queue", "operation_tasks", ["next_attempt_at", "id"], postgresql_where=sa.text(ACTIVE)
    )
    op.create_index("ix_operation_tasks_project", "operation_tasks", ["project_id", "id"])

    op.create_table(
        "task_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("operation_tasks.id"), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        _timestamp("recorded_at", default=True),
    )
    op.create_index("ix_task_steps_task", "task_steps", ["task_id", "id"])


def _create_history() -> None:
    """
    Create ``compute_idempotency`` and ``compute_events``.
    """
    op.create_table(
        "compute_idempotency",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.LargeBinary(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "actor", "operation", "key"),
        sa.ForeignKeyConstraint(["project_id", "task_id"], ["operation_tasks.project_id", "operation_tasks.id"]),
        sa.CheckConstraint("length(key) BETWEEN 1 AND 128", name="key_length"),
        sa.CheckConstraint("octet_length(request_hash) = 32", name="hash_size"),
    )

    op.create_table(
        "compute_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid()),
        sa.Column("task_id", sa.Uuid()),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        _timestamp("recorded_at", default=True),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.ForeignKeyConstraint(["project_id", "task_id"], ["operation_tasks.project_id", "operation_tasks.id"]),
    )
    op.create_index("ix_compute_events_project", "compute_events", ["project_id", "id"])
