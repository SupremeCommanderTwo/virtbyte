"""
Storage pools discovered on nodes, images, templates, ports and retained-disk ownership.
"""

import uuid
from datetime import datetime
from typing import Final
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
    "DiskAttachment",
    "ImageVersion",
    "Network",
    "NetworkPort",
    "RetainedDiskFence",
    "RetentionReceipt",
    "StoragePool",
    "TemplateRequest",
    "VirtualDisk",
    "VmTemplate",
]

SHA256_PATTERN: Final[str] = "'^[0-9a-f]{64}$'"
ACTIVE_ATTACHMENT_STATES: Final[str] = "'RESERVED', 'ATTACHED', 'RECOVERY_REQUIRED'"


class StoragePool(Base):
    """
    A libvirt storage pool a node reported. Observation only, never a reservation.
    """

    __tablename__ = "storage_pools"
    __table_args__ = (
        UniqueConstraint("node_id", "pool_uuid", name="uq_storage_pools_pool"),
        CheckConstraint(
            "capacity_bytes >= 0 AND allocation_bytes >= 0 AND available_bytes >= 0", name="sizes_non_negative"
        ),
        Index("ix_storage_pools_shared_key", "shared_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    # The pool UUID is local to the host; it says nothing about sharing across hosts.
    pool_uuid: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String)
    type: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    capacity_bytes: Mapped[int] = mapped_column(BigInteger)
    allocation_bytes: Mapped[int] = mapped_column(BigInteger)
    available_bytes: Mapped[int] = mapped_column(BigInteger)
    target_path: Mapped[str | None] = mapped_column(String, default=None)
    shared_key: Mapped[str | None] = mapped_column(String, default=None)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Network(Base):
    """
    A libvirt virtual network a node reported. Observation only.
    """

    __tablename__ = "networks"
    __table_args__ = (UniqueConstraint("node_id", "network_uuid", name="uq_networks_network"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    # Local to the host: equal names or UUIDs on two hosts say nothing about equality.
    network_uuid: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column()
    bridge: Mapped[str | None] = mapped_column(String, default=None)
    forward_mode: Mapped[str | None] = mapped_column(String, default=None)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ImageVersion(Base):
    """
    An immutable image version: reserved, uploaded, validated, then READY.
    """

    __tablename__ = "image_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_image_versions_project_id"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint(f"source_sha256 ~ {SHA256_PATTERN}", name="source_sha256_hex"),
        CheckConstraint("source_bytes > 0 AND source_bytes <= 1073741824", name="source_size"),
        CheckConstraint("state IN ('UPLOADING', 'PENDING', 'VALIDATING', 'READY', 'FAILED')", name="state_known"),
        # READY carries a complete, bounded descriptor of the normalized artifact.
        CheckConstraint(
            "state <> 'READY' OR ("
            "(artifact_path IS NOT NULL OR (node_id IS NOT NULL AND pool_uuid IS NOT NULL AND volume_name IS NOT NULL))"
            " AND sha256 IS NOT NULL AND file_bytes IS NOT NULL AND virtual_bytes IS NOT NULL"
            " AND source_format IS NOT NULL"
            f" AND sha256 ~ {SHA256_PATTERN}"
            " AND file_bytes > 0 AND file_bytes <= 2147483648"
            " AND virtual_bytes > 0 AND virtual_bytes <= 137438953472"
            " AND source_format IN ('raw', 'qcow2'))",
            name="ready_descriptor",
        ),
        Index(
            "uq_image_versions_source_path",
            "source_path",
            unique=True,
            postgresql_where=text("source_path IS NOT NULL"),
        ),
        Index(
            "uq_image_versions_artifact_path",
            "artifact_path",
            unique=True,
            postgresql_where=text("artifact_path IS NOT NULL"),
        ),
        Index("ix_image_versions_queue", "created_at", postgresql_where=text("state IN ('PENDING', 'VALIDATING')")),
        Index("ix_image_versions_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String)
    source_sha256: Mapped[str] = mapped_column(String)
    source_bytes: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String, default="UPLOADING")
    # Paths are relative to the configured image directory.
    source_path: Mapped[str | None] = mapped_column(String, default=None)
    artifact_path: Mapped[str | None] = mapped_column(String, default=None)
    node_id: Mapped[UUID | None] = mapped_column(ForeignKey("nodes.id", ondelete="SET NULL"), default=None)
    pool_uuid: Mapped[UUID | None] = mapped_column(default=None)
    volume_name: Mapped[str | None] = mapped_column(String, default=None)
    sha256: Mapped[str | None] = mapped_column(String, default=None)
    file_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    virtual_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    source_format: Mapped[str | None] = mapped_column(String, default=None)
    # Fences an old uploader or validator: only the current epoch may publish.
    claim_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class VmTemplate(Base):
    """
    An immutable set of sizing and hardware defaults bound to one READY image version.
    """

    __tablename__ = "vm_templates"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "image_version_id"], ["image_versions.project_id", "image_versions.id"]),
        UniqueConstraint("project_id", "id", name="uq_vm_templates_project_id"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("vcpus BETWEEN 1 AND 256", name="vcpus_range"),
        CheckConstraint("memory_mib BETWEEN 64 AND 1048576", name="memory_range"),
        CheckConstraint("disk_gib BETWEEN 1 AND 1024", name="disk_range"),
        Index("ix_vm_templates_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String)
    image_version_id: Mapped[UUID] = mapped_column()
    vcpus: Mapped[int] = mapped_column(Integer)
    memory_mib: Mapped[int] = mapped_column(BigInteger)
    disk_gib: Mapped[int] = mapped_column(BigInteger)
    hardware: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class TemplateRequest(Base):
    """
    Remembers which template an ``Idempotency-Key`` created.
    """

    __tablename__ = "template_requests"
    __table_args__ = (
        PrimaryKeyConstraint("project_id", "actor", "key"),
        ForeignKeyConstraint(["project_id", "template_id"], ["vm_templates.project_id", "vm_templates.id"]),
        CheckConstraint("length(key) BETWEEN 1 AND 128", name="key_length"),
        CheckConstraint("octet_length(request_hash) = 32", name="hash_size"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    actor: Mapped[str] = mapped_column(String)
    key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[bytes] = mapped_column(LargeBinary)
    template_id: Mapped[UUID] = mapped_column()


class VirtualDisk(Base):
    """
    A root, data or seed disk reserved on a pool; retained disks can be reattached.
    """

    __tablename__ = "virtual_disks"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        ForeignKeyConstraint(["project_id", "origin_vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        ForeignKeyConstraint(["project_id", "image_version_id"], ["image_versions.project_id", "image_versions.id"]),
        UniqueConstraint("vm_id", "role", "slot", name="uq_virtual_disks_slot"),
        CheckConstraint("role IN ('root', 'cloud_init', 'data')", name="role_known"),
        CheckConstraint("slot >= 0", name="slot_non_negative"),
        CheckConstraint("attachment_epoch >= 1", name="epoch_positive"),
        CheckConstraint("capacity_bytes > 0", name="capacity_positive"),
        CheckConstraint(
            "state IN ('RESERVED', 'READY', 'RECOVERY_REQUIRED', 'RETAINED', 'RELEASED')", name="state_known"
        ),
        Index("ix_virtual_disks_project", "project_id", "id"),
        Index("ix_virtual_disks_pool", "pool_id"),
        Index("ix_virtual_disks_owner", "project_id", "owner_user_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    vm_id: Mapped[UUID] = mapped_column()
    # Immutable provenance: which VM originally created the volume and owns ``volume_name``.
    origin_vm_id: Mapped[UUID] = mapped_column(default=lambda ctx: ctx.get_current_parameters()["vm_id"])
    pool_id: Mapped[UUID] = mapped_column(ForeignKey("storage_pools.id"))
    volume_name: Mapped[str] = mapped_column(String)
    # ``root``, ``cloud_init`` (seed media) or ``data``; ``slot`` numbers data disks.
    role: Mapped[str] = mapped_column(String, default="root", server_default="root")
    slot: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attachment_epoch: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    capacity_bytes: Mapped[int] = mapped_column(BigInteger)
    image_version_id: Mapped[UUID | None] = mapped_column(default=None)
    storage_policy_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("storage_policies.id", ondelete="SET NULL"), default=None
    )
    read_iops_sec: Mapped[int | None] = mapped_column(Integer, default=None)
    write_iops_sec: Mapped[int | None] = mapped_column(Integer, default=None)
    read_bytes_sec: Mapped[int | None] = mapped_column(BigInteger, default=None)
    write_bytes_sec: Mapped[int | None] = mapped_column(BigInteger, default=None)
    thin_provisioned: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    state: Mapped[str] = mapped_column(String, default="RESERVED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class NetworkPort(Base):
    """
    A virtual NIC of a managed VM on a node's network.
    """

    __tablename__ = "network_ports"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        UniqueConstraint("mac", name="uq_network_ports_mac"),
        UniqueConstraint("vm_id", "slot", name="uq_network_ports_slot"),
        CheckConstraint("slot >= 0", name="slot_non_negative"),
        Index("ix_network_ports_vm", "vm_id"),
        Index("ix_network_ports_network", "network_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    vm_id: Mapped[UUID] = mapped_column()
    network_id: Mapped[UUID] = mapped_column(ForeignKey("networks.id"))
    slot: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    mac: Mapped[str] = mapped_column(String)
    security_group_name: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class RetainedDiskFence(Base):
    """
    Permanent fence retiring whole-set cleanup authority on a source deleted VM once reused.
    """

    __tablename__ = "retained_disk_fences"

    source_vm_id: Mapped[UUID] = mapped_column(ForeignKey("managed_vms.id"), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    fenced_by_vm_id: Mapped[UUID] = mapped_column()
    disk_id: Mapped[UUID] = mapped_column(ForeignKey("virtual_disks.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class DiskAttachment(Base):
    """
    Epoch-guarded attachment history of a retained disk reattached to a target VM.
    """

    __tablename__ = "disk_attachments"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        UniqueConstraint("disk_id", "epoch", name="uq_disk_attachments_epoch"),
        CheckConstraint("epoch >= 1", name="epoch_positive"),
        CheckConstraint("slot >= 1", name="slot_positive"),
        CheckConstraint(
            "state IN ('RESERVED', 'ATTACHED', 'DETACHED', 'RECOVERY_REQUIRED')",
            name="state_known",
        ),
        Index(
            "uq_disk_attachments_active_disk",
            "disk_id",
            unique=True,
            postgresql_where=text(f"state IN ({ACTIVE_ATTACHMENT_STATES})"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    disk_id: Mapped[UUID] = mapped_column(ForeignKey("virtual_disks.id"))
    vm_id: Mapped[UUID] = mapped_column()
    epoch: Mapped[int] = mapped_column(Integer)
    slot: Mapped[int] = mapped_column(Integer)
    pool_id: Mapped[UUID] = mapped_column(ForeignKey("storage_pools.id"))
    state: Mapped[str] = mapped_column(String, default="RESERVED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class RetentionReceipt(Base):
    """
    Immutable receipt recorded atomically when a retained disk survives VM deletion.
    """

    __tablename__ = "retention_receipts"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        UniqueConstraint("task_id", "disk_id", name="uq_retention_receipts_task_disk"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    vm_id: Mapped[UUID] = mapped_column()
    task_id: Mapped[UUID] = mapped_column(ForeignKey("operation_tasks.id"))
    disk_id: Mapped[UUID] = mapped_column(ForeignKey("virtual_disks.id"))
    capacity_bytes: Mapped[int] = mapped_column(BigInteger)
    role: Mapped[str] = mapped_column(String)
    slot: Mapped[int] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
