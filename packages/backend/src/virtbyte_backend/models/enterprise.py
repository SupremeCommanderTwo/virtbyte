"""
Enterprise identity providers (LDAP/SAML), custom RBAC roles, object ACLs, billing rates and usage samples.
"""

import uuid
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["BillingRate", "CustomRole", "IdentityProvider", "ObjectPermission", "UsageSample", "UserQuota"]

ACL_RESOURCE_KINDS: Final[str] = (
    "'vm', 'disk', 'pool', 'network', 'ip_allocation', 'security_group', 'template', 'image', 'iso', 'backup'"
)


class IdentityProvider(Base):
    """
    An external enterprise authentication provider configuration (``ldap``, ``saml``, or ``oidc``).
    """

    __tablename__ = "identity_providers"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("kind IN ('ldap', 'saml', 'oidc')", name="kind_known"),
        Index("ix_identity_providers_kind", "kind"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String, unique=True)
    kind: Mapped[str] = mapped_column(String)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    config: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class CustomRole(Base):
    """
    A reusable custom RBAC role holding explicit permission names.
    """

    __tablename__ = "custom_roles"
    __table_args__ = (CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[str] = mapped_column(String, default="", server_default="")
    permissions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class ObjectPermission(Base):
    """
    Fine-grained per-object permission assignment inside a project.
    """

    __tablename__ = "object_permissions"
    __table_args__ = (
        CheckConstraint(f"resource_kind IN ({ACL_RESOURCE_KINDS})", name="resource_kind_known"),
        Index("ix_object_permissions_lookup", "project_id", "subject_user_id", "resource_kind", "resource_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    subject_user_id: Mapped[UUID] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"))
    resource_kind: Mapped[str] = mapped_column(String)
    resource_id: Mapped[UUID] = mapped_column()
    role_id: Mapped[UUID | None] = mapped_column(ForeignKey("custom_roles.id", ondelete="SET NULL"), default=None)
    permissions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class BillingRate(Base):
    """
    Showback/chargeback unit rates per resource-hour (stored in integer cents or hundredths of a cent).
    """

    __tablename__ = "billing_rates"
    __table_args__ = (
        CheckConstraint("vcpu_hour_cents >= 0", name="vcpu_non_neg"),
        CheckConstraint("memory_gib_hour_cents >= 0", name="mem_non_neg"),
        CheckConstraint("storage_gib_hour_cents >= 0", name="storage_non_neg"),
        CheckConstraint("backup_gib_hour_cents >= 0", name="backup_non_neg"),
        Index("ix_billing_rates_project", "project_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    currency: Mapped[str] = mapped_column(String, default="USD", server_default="USD")
    vcpu_hour_cents: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    memory_gib_hour_cents: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    storage_gib_hour_cents: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    backup_gib_hour_cents: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class UsageSample(Base):
    """
    Point-in-time resource metering snapshot for a tenant project.
    """

    __tablename__ = "usage_samples"
    __table_args__ = (Index("ix_usage_samples_project_time", "project_id", "sampled_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    vm_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    running_vcpus: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    memory_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    storage_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    snapshot_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    backup_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class UserQuota(Base):
    """
    Optional per-user resource caps, scoped globally (``project_id IS NULL``) or to one project.
    """

    __tablename__ = "user_quotas"
    __table_args__ = (
        CheckConstraint("max_vms IS NULL OR max_vms >= 0", name="max_vms_non_negative"),
        CheckConstraint("max_vcpus IS NULL OR max_vcpus >= 0", name="max_vcpus_non_negative"),
        CheckConstraint("max_memory_bytes IS NULL OR max_memory_bytes >= 0", name="max_memory_non_negative"),
        CheckConstraint("max_disk_bytes IS NULL OR max_disk_bytes >= 0", name="max_disk_non_negative"),
        CheckConstraint("max_snapshot_bytes IS NULL OR max_snapshot_bytes >= 0", name="max_snapshot_non_negative"),
        CheckConstraint("max_backup_bytes IS NULL OR max_backup_bytes >= 0", name="max_backup_non_negative"),
        Index(
            "uq_user_quotas_global",
            "user_id",
            unique=True,
            postgresql_where=text("project_id IS NULL"),
        ),
        Index(
            "uq_user_quotas_project",
            "project_id",
            "user_id",
            unique=True,
            postgresql_where=text("project_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"))
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    max_vms: Mapped[int | None] = mapped_column(BigInteger, default=None)
    max_vcpus: Mapped[int | None] = mapped_column(BigInteger, default=None)
    max_memory_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    max_disk_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    max_snapshot_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    max_backup_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
