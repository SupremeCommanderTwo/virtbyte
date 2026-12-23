"""
Managed host storage pools, storage policies, ISO images and OVA exports ORM models.
"""

import uuid
from datetime import datetime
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

__all__ = [
    "IsoImage",
    "ManagedStoragePool",
    "OvaExport",
    "PlatformSetting",
    "StoragePolicy",
]


class ManagedStoragePool(Base):
    """
    A host storage pool created or reconciled via ``CAPABILITY_STORAGE_ADMIN``.
    """

    __tablename__ = "managed_storage_pools"
    __table_args__ = (
        UniqueConstraint("node_id", "name", name="uq_managed_storage_pools_name"),
        CheckConstraint("pool_type IN ('dir', 'netfs', 'iscsi', 'logical')", name="pool_type_known"),
        CheckConstraint("state IN ('ACTIVE', 'FAILED')", name="state_known"),
        Index("ix_managed_storage_pools_cluster", "cluster_id", "shared_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    cluster_id: Mapped[UUID | None] = mapped_column(ForeignKey("clusters.id", ondelete="SET NULL"), default=None)
    libvirt_uuid: Mapped[UUID | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String)
    pool_type: Mapped[str] = mapped_column(String)
    target_path: Mapped[str] = mapped_column(String)
    shared_key: Mapped[str | None] = mapped_column(String, default=None)
    source_config: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    autostart: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    state: Mapped[str] = mapped_column(String, default="ACTIVE")
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class StoragePolicy(Base):
    """
    Placement and disk-tuning defaults applied across storage pools.
    """

    __tablename__ = "storage_policies"
    __table_args__ = (
        UniqueConstraint("name", name="uq_storage_policies_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(String, default="", server_default="")
    pool_types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    disk_cache: Mapped[str | None] = mapped_column(String, default=None)
    disk_discard: Mapped[str | None] = mapped_column(String, default=None)
    read_iops_sec: Mapped[int | None] = mapped_column(Integer, default=None)
    write_iops_sec: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class IsoImage(Base):
    """
    A project-owned read-only ISO image in the ISO library.
    """

    __tablename__ = "iso_images"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("size_bytes > 0 AND size_bytes <= 4294967296", name="size_positive"),
        CheckConstraint("state IN ('UPLOADING', 'READY', 'FAILED')", name="state_known"),
        Index("ix_iso_images_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    artifact_path: Mapped[str | None] = mapped_column(String, default=None)
    node_id: Mapped[UUID | None] = mapped_column(ForeignKey("nodes.id", ondelete="SET NULL"), default=None)
    pool_uuid: Mapped[UUID | None] = mapped_column(default=None)
    volume_name: Mapped[str | None] = mapped_column(String, default=None)
    state: Mapped[str] = mapped_column(String, default="UPLOADING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class OvaExport(Base):
    """
    A durable VM-to-OVA export record backed by an archive on the host agent.
    """

    __tablename__ = "ova_exports"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        CheckConstraint("state IN ('QUEUED', 'READY', 'FAILED')", name="state_known"),
        Index("ix_ova_exports_vm", "vm_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    name: Mapped[str] = mapped_column(String)
    filename: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, default="QUEUED")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    sha256: Mapped[str | None] = mapped_column(String, default=None)
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class PlatformSetting(Base):
    """
    Key-value control-plane runtime setting persisted across backend restarts.
    """

    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
