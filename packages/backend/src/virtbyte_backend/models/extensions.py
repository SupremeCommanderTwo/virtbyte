"""
ORM models for host device reservations, offsite S3 backup targets, SSH key vault, and cloud-init snippets.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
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
    "BackupTarget",
    "CloudInitSnippet",
    "HostDeviceReservation",
    "SshKeyVault",
]


class HostDeviceReservation(Base):
    """
    Host PCI or USB device discovered on a node and optionally reserved by a VM.
    """

    __tablename__ = "host_devices"
    __table_args__ = (
        UniqueConstraint("node_id", "device_name", name="uq_host_devices_node_device"),
        Index("ix_host_devices_vm", "vm_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    device_name: Mapped[str] = mapped_column(String)
    capability: Mapped[str] = mapped_column(String)
    vendor_id: Mapped[str | None] = mapped_column(String, default=None)
    vendor_name: Mapped[str | None] = mapped_column(String, default=None)
    product_id: Mapped[str | None] = mapped_column(String, default=None)
    product_name: Mapped[str | None] = mapped_column(String, default=None)
    pci_domain: Mapped[str | None] = mapped_column(String, default=None)
    pci_bus: Mapped[str | None] = mapped_column(String, default=None)
    pci_slot: Mapped[str | None] = mapped_column(String, default=None)
    pci_function: Mapped[str | None] = mapped_column(String, default=None)
    driver: Mapped[str | None] = mapped_column(String, default=None)
    iommu_group: Mapped[int | None] = mapped_column(Integer, default=None)
    vm_id: Mapped[UUID | None] = mapped_column(ForeignKey("managed_vms.id", ondelete="SET NULL"), default=None)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), default=None)
    detached_from_host: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class BackupTarget(Base):
    """
    Offsite S3 or S3-compatible backup replication destination with envelope encryption settings.
    """

    __tablename__ = "backup_targets"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_backup_targets_project_name"),
        CheckConstraint("kind IN ('s3', 's3-compatible')", name="kind_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String, default="s3", server_default="s3")
    endpoint_url: Mapped[str] = mapped_column(String)
    bucket: Mapped[str] = mapped_column(String)
    region: Mapped[str] = mapped_column(String, default="us-east-1", server_default="us-east-1")
    prefix: Mapped[str] = mapped_column(String, default="virtbyte/", server_default="virtbyte/")
    access_key_id: Mapped[str] = mapped_column(String)
    secret_key_enc: Mapped[str] = mapped_column(String)
    encryption_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class SshKeyVault(Base):
    """
    Reusable project SSH public key registered in the control-plane vault.
    """

    __tablename__ = "ssh_keys"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_ssh_keys_project_name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    public_key: Mapped[str] = mapped_column(String)
    fingerprint: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class CloudInitSnippet(Base):
    """
    Reusable cloud-init user-data template owned by a project.
    """

    __tablename__ = "cloud_init_snippets"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_cloud_init_snippets_project_name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String, default=None)
    user_data: Mapped[str] = mapped_column(String)
    packages: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    default_username: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
