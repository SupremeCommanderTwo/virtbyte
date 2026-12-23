"""
ORM models for vSphere-style tag categories, tags, tag assignments, and multi-tier vApps.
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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = [
    "FolderItem",
    "HostComplianceProfile",
    "HostRemediationRun",
    "InventoryFolder",
    "Tag",
    "TagAssignment",
    "TagCategory",
    "Vapp",
    "VappMember",
]


class TagCategory(Base):
    """
    Logical grouping for vSphere tags defining cardinality and allowed object types.
    """

    __tablename__ = "tag_categories"
    __table_args__ = (
        CheckConstraint("cardinality IN ('single', 'multiple')", name="cardinality_known"),
        Index(
            "uq_tag_categories_global_name",
            func.lower(text("name")),
            unique=True,
            postgresql_where=text("project_id IS NULL"),
        ),
        Index(
            "uq_tag_categories_project_name",
            "project_id",
            func.lower(text("name")),
            unique=True,
            postgresql_where=text("project_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    cardinality: Mapped[str] = mapped_column(String(16), default="multiple", server_default="multiple")
    associable_types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Tag(Base):
    """
    User-defined label belonging to one ``TagCategory``.
    """

    __tablename__ = "tags"
    __table_args__ = (
        UniqueConstraint("category_id", "name", name="uq_tags_category_name"),
        Index("ix_tags_category", "category_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    category_id: Mapped[UUID] = mapped_column(ForeignKey("tag_categories.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    color: Mapped[str] = mapped_column(String(24), default="indigo", server_default="indigo")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TagAssignment(Base):
    """
    Association attaching one ``Tag`` to a VM, vApp, node, pool, network, or disk.
    """

    __tablename__ = "tag_assignments"
    __table_args__ = (
        UniqueConstraint("tag_id", "resource_kind", "resource_id", name="uq_tag_assignments_tag_resource"),
        Index("ix_tag_assignments_resource", "resource_kind", "resource_id"),
        Index("ix_tag_assignments_project_tag", "project_id", "tag_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    tag_id: Mapped[UUID] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"))
    category_id: Mapped[UUID] = mapped_column(ForeignKey("tag_categories.id", ondelete="CASCADE"))
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    resource_kind: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[UUID] = mapped_column()
    assigned_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Vapp(Base):
    """
    Multi-VM application container coordinating ordered startup and reverse shutdown tiers.
    """

    __tablename__ = "vapps"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_vapps_project_name"),
        CheckConstraint("shutdown_action IN ('shutdown', 'poweroff')", name="shutdown_action_known"),
        Index("ix_vapps_project", "project_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    shutdown_action: Mapped[str] = mapped_column(String(16), default="shutdown", server_default="shutdown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VappMember(Base):
    """
    One VM membership inside a ``Vapp`` with boot order tier and transition delays.
    """

    __tablename__ = "vapp_members"
    __table_args__ = (
        UniqueConstraint("vapp_id", "vm_id", name="uq_vapp_members_vapp_vm"),
        CheckConstraint(
            "boot_order >= 1 AND start_delay_seconds >= 0 AND stop_delay_seconds >= 0",
            name="tier_delays_valid",
        ),
        CheckConstraint("startup_action IN ('power_on', 'none')", name="startup_action_known"),
        Index("ix_vapp_members_vapp_order", "vapp_id", "boot_order"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    vapp_id: Mapped[UUID] = mapped_column(ForeignKey("vapps.id", ondelete="CASCADE"))
    vm_id: Mapped[UUID] = mapped_column(ForeignKey("managed_vms.id", ondelete="CASCADE"))
    boot_order: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    start_delay_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    stop_delay_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    wait_for_guest: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    startup_action: Mapped[str] = mapped_column(String(16), default="power_on", server_default="power_on")


class HostComplianceProfile(Base):
    """
    Cluster-level baseline defining host compliance rules for vLCM-style scanning and remediation.
    """

    __tablename__ = "host_compliance_profiles"
    __table_args__ = (
        UniqueConstraint("cluster_id", name="uq_host_compliance_profiles_cluster"),
        CheckConstraint("max_pending_security_patches >= 0", name="max_sec_patches_nonneg"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    require_kvm: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    required_pools: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    required_networks: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    required_capabilities: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    max_pending_security_patches: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    auto_evacuate: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HostRemediationRun(Base):
    """
    Recorded rolling remediation sweep executed sequentially across non-compliant cluster hosts.
    """

    __tablename__ = "host_remediation_runs"
    __table_args__ = (
        CheckConstraint("status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')", name="status_known"),
        Index("ix_host_remediation_runs_cluster", "cluster_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    actor: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(32), default="RUNNING")
    nodes_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    nodes_remediated: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    nodes_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    results: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InventoryFolder(Base):
    """
    Nested vSphere-style folder for organizing VMs, templates, and vApps inside a project.
    """

    __tablename__ = "inventory_folders"
    __table_args__ = (
        CheckConstraint("kind IN ('vm', 'template', 'mixed')", name="kind_known"),
        Index(
            "uq_inventory_folders_root_name",
            "project_id",
            func.lower(text("name")),
            unique=True,
            postgresql_where=text("parent_id IS NULL"),
        ),
        Index(
            "uq_inventory_folders_child_name",
            "project_id",
            "parent_id",
            func.lower(text("name")),
            unique=True,
            postgresql_where=text("parent_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("inventory_folders.id", ondelete="CASCADE"), default=None)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(24), default="mixed", server_default="mixed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FolderItem(Base):
    """
    Places a project VM, template, or vApp inside one ``InventoryFolder``.
    """

    __tablename__ = "folder_items"
    __table_args__ = (
        UniqueConstraint("project_id", "resource_kind", "resource_id", name="uq_folder_items_resource"),
        CheckConstraint("resource_kind IN ('vm', 'template', 'vapp')", name="resource_kind_known"),
        Index("ix_folder_items_folder", "folder_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("inventory_folders.id", ondelete="CASCADE"))
    resource_kind: Mapped[str] = mapped_column(String(24))
    resource_id: Mapped[UUID] = mapped_column()
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
