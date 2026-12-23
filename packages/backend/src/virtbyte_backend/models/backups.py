"""
ORM models for checksummed VM backups and recurring backup schedules.
"""

import uuid
from datetime import datetime
from typing import Any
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
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["BackupSchedule", "VmBackup"]


class BackupSchedule(Base):
    """
    Recurring backup schedule and retention policy attached to one VM.
    """

    __tablename__ = "backup_schedules"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        CheckConstraint("retention_count BETWEEN 1 AND 100", name="retention_range"),
        Index("ix_backup_schedules_due", "enabled", "next_run_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    vm_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String)
    cron_expr: Mapped[str] = mapped_column(String)
    retention_count: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class VmBackup(Base):
    """
    A full, checksummed VM backup exported to a host backup repository.
    """

    __tablename__ = "vm_backups"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        UniqueConstraint("vm_id", "name", name="uq_vm_backups_name"),
        CheckConstraint(
            "state IN ('QUEUED', 'READY', 'RESTORING', 'DELETING', 'FAILED')",
            name="state_known",
        ),
        Index("ix_vm_backups_vm", "vm_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    vm_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    schedule_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("backup_schedules.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, default="QUEUED")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    checksums: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict, server_default="{}")
    disks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    error: Mapped[str | None] = mapped_column(String, default=None)
    replicated_target_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("backup_targets.id", ondelete="SET NULL"), default=None
    )
    replicated_object_key: Mapped[str | None] = mapped_column(String, default=None)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
