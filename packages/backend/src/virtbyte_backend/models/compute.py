"""
Managed VMs, the durable tasks that act on them, and their history.
"""

import uuid
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = [
    "ComputeEvent",
    "ComputeIdempotency",
    "ConsoleSession",
    "ManagedVm",
    "OperationTask",
    "TaskStep",
    "VmSnapshot",
]

ACTIVE_STATUSES: Final[str] = "'PENDING', 'RUNNING', 'WAITING'"
DRIFT_KINDS: Final[str] = "'POWER_MISMATCH', 'MISSING_DOMAIN', 'SIZE_MISMATCH', 'UNEXPECTED_DOMAIN'"


class ManagedVm(Base):
    """
    A libvirt guest the platform has taken responsibility for.
    """

    __tablename__ = "managed_vms"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_managed_vms_project_id"),
        CheckConstraint("length(name) BETWEEN 1 AND 512", name="name_length"),
        CheckConstraint("vcpus BETWEEN 1 AND 65536", name="vcpus_range"),
        CheckConstraint("memory_bytes > 0", name="memory_positive"),
        CheckConstraint("generation > 0", name="generation_positive"),
        CheckConstraint("origin IN ('adopted', 'provisioned')", name="origin_known"),
        ForeignKeyConstraint(["project_id", "image_version_id"], ["image_versions.project_id", "image_versions.id"]),
        CheckConstraint("desired_power IN ('unchanged', 'running', 'stopped')", name="desired_power_known"),
        CheckConstraint(f"drift_kind IS NULL OR drift_kind IN ({DRIFT_KINDS})", name="drift_kind_known"),
        Index("ix_managed_vms_project", "project_id", "id"),
        Index("ix_managed_vms_owner", "project_id", "owner_user_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    # One guest belongs to one managed VM, whatever node reports it.
    libvirt_uuid: Mapped[UUID] = mapped_column(unique=True)
    name: Mapped[str] = mapped_column(String)
    vcpus: Mapped[int] = mapped_column(BigInteger)
    memory_bytes: Mapped[int] = mapped_column(BigInteger)
    # Advances with every new intent, so a stale browser cannot replace newer intent.
    generation: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    desired_power: Mapped[str] = mapped_column(String, default="unchanged", server_default="unchanged")
    # False until the agent has verified and bound the guest (the claim task).
    adopted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # The READY image a provisioned VM's disk was populated from, if any.
    image_version_id: Mapped[UUID | None] = mapped_column(default=None)
    # Optional mounted ISO image (library CD-ROM) and storage policy.
    iso_image_id: Mapped[UUID | None] = mapped_column(ForeignKey("iso_images.id", ondelete="SET NULL"), default=None)
    storage_policy_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("storage_policies.id", ondelete="SET NULL"), default=None
    )
    # What the platform shows; the libvirt name never changes. ``None`` means ``name``.
    display_name: Mapped[str | None] = mapped_column(String, default=None)
    # The typed hardware profile a provisioned VM was last configured with.
    hardware: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # Set when the VM's definition was removed; the row stays as a tombstone so its
    # tasks, events and retained disks keep their history.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # ``adopted`` or ``provisioned``.
    origin: Mapped[str] = mapped_column(String, default="adopted", server_default="adopted")
    drift_kind: Mapped[str | None] = mapped_column(String, default=None)
    drift_detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OperationTask(Base):
    """
    One durable, retryable command for one VM.
    """

    __tablename__ = "operation_tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_operation_tasks_project_id"),
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        CheckConstraint(
            "kind IN ('claim', 'start', 'shutdown', 'provision', 'force_stop',"
            " 'configure', 'delete', 'cleanup', 'snapshot_create',"
            " 'snapshot_revert', 'snapshot_delete', 'backup_create',"
            " 'backup_restore', 'backup_delete', 'disk_move', 'ova_export',"
            " 'hot_plug_cpu_mem', 'hot_plug_device', 'disk_resize', 'vm_clone',"
            " 'live_migrate', 'ft_configure', 'reboot', 'force_reboot')",
            name="kind_known",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'WAITING', 'SUCCEEDED', 'FAILED', 'SUPERSEDED')", name="status_known"
        ),
        CheckConstraint("generation > 0 AND attempts >= 0", name="counters_valid"),
        # At most one unfinished task per VM; a held task keeps its place.
        Index(
            "uq_operation_tasks_active_vm",
            "vm_id",
            unique=True,
            postgresql_where=text(f"status IN ({ACTIVE_STATUSES})"),
        ),
        # Each task has at most one direct successor.
        Index("uq_operation_tasks_retry_of", "retry_of", unique=True, postgresql_where=text("retry_of IS NOT NULL")),
        Index(
            "ix_operation_tasks_queue", "next_attempt_at", "id", postgresql_where=text(f"status IN ({ACTIVE_STATUSES})")
        ),
        Index("ix_operation_tasks_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    command_id: Mapped[UUID] = mapped_column(unique=True, default=uuid.uuid4)
    command: Mapped[dict[str, Any]] = mapped_column(JSONB)
    kind: Mapped[str] = mapped_column(String)
    generation: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String, default="PENDING")
    stage: Mapped[str] = mapped_column(String, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claim_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    worker_id: Mapped[str | None] = mapped_column(String, default=None)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String, default=None)
    # Automatic delivery stopped; only an administrator may move the task on.
    requires_operator: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    retry_of: Mapped[UUID | None] = mapped_column(ForeignKey("operation_tasks.id"), default=None)
    recovery_reason: Mapped[str | None] = mapped_column(String, default=None)
    # The power state the agent saw when it finished the command.
    observed_state: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskStep(Base):
    """
    A stage a task passed through.
    """

    __tablename__ = "task_steps"
    __table_args__ = (Index("ix_task_steps_task", "task_id", "id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("operation_tasks.id"))
    stage: Mapped[str] = mapped_column(String)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ComputeIdempotency(Base):
    """
    Remembers which task an ``Idempotency-Key`` created.
    """

    __tablename__ = "compute_idempotency"
    __table_args__ = (
        PrimaryKeyConstraint("project_id", "actor", "operation", "key"),
        ForeignKeyConstraint(["project_id", "task_id"], ["operation_tasks.project_id", "operation_tasks.id"]),
        CheckConstraint("length(key) BETWEEN 1 AND 128", name="key_length"),
        CheckConstraint("octet_length(request_hash) = 32", name="hash_size"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    actor: Mapped[str] = mapped_column(String)
    operation: Mapped[str] = mapped_column(String)
    key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[bytes] = mapped_column(LargeBinary)
    task_id: Mapped[UUID] = mapped_column()


class ComputeEvent(Base):
    """
    An audit record of a compute action or an agent's outcome.
    """

    __tablename__ = "compute_events"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        ForeignKeyConstraint(["project_id", "task_id"], ["operation_tasks.project_id", "operation_tasks.id"]),
        Index("ix_compute_events_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID | None] = mapped_column(default=None)
    task_id: Mapped[UUID | None] = mapped_column(default=None)
    actor: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    request_id: Mapped[str] = mapped_column(String)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConsoleSession(Base):
    """
    Temporary authority to open one console; it is not a durable task.
    """

    __tablename__ = "console_sessions"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        CheckConstraint("state IN ('GRANTED', 'ACTIVE', 'CLOSED')", name="state_known"),
        CheckConstraint("protocol IN ('vnc', 'spice', 'serial')", name="protocol_known"),
        Index("ix_console_sessions_live", "node_id", "created_at", postgresql_where=text("state <> 'CLOSED'")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    actor: Mapped[str] = mapped_column(String)
    protocol: Mapped[str] = mapped_column(String, default="vnc", server_default="vnc")
    # Hashes only: the ticket is in an HttpOnly cookie, the browser is its session.
    browser_hash: Mapped[bytes] = mapped_column(LargeBinary)
    ticket_hash: Mapped[bytes] = mapped_column(LargeBinary)
    # The backend process that granted it, and optional shared HMAC tag for multi-process redemption.
    backend_id: Mapped[UUID] = mapped_column()
    grant_mac: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    redeemed_by_backend_id: Mapped[UUID | None] = mapped_column(default=None)
    generation: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String, default="GRANTED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    connect_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VmSnapshot(Base):
    """
    An offline snapshot of a stopped, platform-made VM.

    ``config`` is the size and hardware the VM had, which reverting restores: libvirt
    brings back the whole definition with the disks.
    """

    __tablename__ = "vm_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("state IN ('CREATING', 'READY', 'FAILED', 'DELETING')", name="state_known"),
        Index("uq_vm_snapshots_name", "vm_id", func.lower(text("name")), unique=True),
        Index("ix_vm_snapshots_vm", "vm_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String, default=None)
    state: Mapped[str] = mapped_column(String, default="CREATING")
    live: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    include_memory: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("vm_snapshots.id", ondelete="SET NULL"), default=None)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
