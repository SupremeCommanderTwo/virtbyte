"""
ORM models for Content Libraries (subscribed/local catalogs) and OS Customization Specifications.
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
    "ContentLibrary",
    "ContentLibraryItem",
    "CustomizationSpec",
]

SHA256_PATTERN: Final[str] = "'^[0-9a-f]{64}$'"


class ContentLibrary(Base):
    """
    A local or subscribed OS/ISO catalog repository scoped to a project.
    """

    __tablename__ = "content_libraries"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_content_libraries_project_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("library_type IN ('local', 'subscribed')", name="library_type_known"),
        CheckConstraint("sync_status IN ('idle', 'syncing', 'synced', 'failed')", name="sync_status_known"),
        CheckConstraint("sync_interval_minutes BETWEEN 5 AND 10080", name="sync_interval_bounds"),
        Index("ix_content_libraries_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    library_type: Mapped[str] = mapped_column(String, default="local", server_default="local")
    subscription_url: Mapped[str | None] = mapped_column(String, default=None)
    auto_sync: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    sync_interval_minutes: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    sync_status: Mapped[str] = mapped_column(String, default="idle", server_default="idle")
    sync_error: Mapped[str | None] = mapped_column(String, default=None)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    description: Mapped[str] = mapped_column(String, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class ContentLibraryItem(Base):
    """
    One versioned disk image or ISO catalog entry within a ``ContentLibrary``.
    """

    __tablename__ = "content_library_items"
    __table_args__ = (
        UniqueConstraint("library_id", "name", "version", name="uq_content_library_items_ver"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("length(version) BETWEEN 1 AND 64", name="version_length"),
        CheckConstraint("item_type IN ('qcow2', 'raw', 'iso')", name="item_type_known"),
        CheckConstraint(f"sha256 ~ {SHA256_PATTERN}", name="sha256_hex"),
        CheckConstraint("file_bytes > 0 AND file_bytes <= 4294967296", name="file_bytes_bounds"),
        Index("ix_content_library_items_project", "project_id", "library_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    library_id: Mapped[UUID] = mapped_column(ForeignKey("content_libraries.id", ondelete="CASCADE"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    item_type: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String, default="1.0", server_default="1.0")
    os_family: Mapped[str | None] = mapped_column(String, default=None)
    sha256: Mapped[str] = mapped_column(String)
    file_bytes: Mapped[int] = mapped_column(BigInteger)
    virtual_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    source_url: Mapped[str | None] = mapped_column(String, default=None)
    cached_image_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("image_versions.id", ondelete="SET NULL"), default=None
    )
    cached_iso_id: Mapped[UUID | None] = mapped_column(ForeignKey("iso_images.id", ondelete="SET NULL"), default=None)
    checksum_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class CustomizationSpec(Base):
    """
    Reusable guest OS customization profile rendered into NoCloud settings at deploy/clone time.
    """

    __tablename__ = "customization_specs"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_customization_specs_project_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("os_family IN ('linux', 'windows')", name="os_family_known"),
        Index("ix_customization_specs_project", "project_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    os_family: Mapped[str] = mapped_column(String, default="linux", server_default="linux")
    hostname_pattern: Mapped[str] = mapped_column(String, default="{name}", server_default="{name}")
    username: Mapped[str] = mapped_column(String, default="ubuntu", server_default="ubuntu")
    ssh_authorized_keys: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    timezone: Mapped[str | None] = mapped_column(String, default=None)
    dns_domain: Mapped[str | None] = mapped_column(String, default=None)
    ntp_servers: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    dhcp4: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    ipv4_cidr: Mapped[str | None] = mapped_column(String, default=None)
    gateway4: Mapped[str | None] = mapped_column(String, default=None)
    nameservers: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    packages: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    description: Mapped[str] = mapped_column(String, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
