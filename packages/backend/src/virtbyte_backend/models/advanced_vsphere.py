"""
ORM models for Proactive HA, Distributed Power Management (DPM), KMS disk encryption, and multi-site federation.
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
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = [
    "DiskEncryptionBinding",
    "DpmRecommendation",
    "FederationSite",
    "HostPowerState",
    "KmsKey",
    "ProactiveHealthEvent",
]


class HostPowerState(Base):
    """
    Power standby / active status tracked for cluster Distributed Power Management (DPM).
    """

    __tablename__ = "host_power_states"
    __table_args__ = (
        CheckConstraint("power_state IN ('active', 'standby', 'waking', 'powering_off')", name="power_state_known"),
    )

    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True)
    power_state: Mapped[str] = mapped_column(String, default="active", server_default="active")
    wake_mac: Mapped[str | None] = mapped_column(String, default=None)
    last_reason: Mapped[str | None] = mapped_column(String, default=None)
    last_transition_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class DpmRecommendation(Base):
    """
    Generated DPM power-saving recommendation to place an idle host in standby or wake a standby host.
    """

    __tablename__ = "dpm_recommendations"
    __table_args__ = (
        CheckConstraint("action IN ('enter_standby', 'wake_host')", name="action_known"),
        CheckConstraint("status IN ('PENDING', 'APPLIED', 'DISMISSED')", name="status_known"),
        Index("ix_dpm_recommendations_cluster", "cluster_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="PENDING", server_default="PENDING")
    reason: Mapped[str] = mapped_column(String)
    cluster_load_percent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    migrations_planned: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ProactiveHealthEvent(Base):
    """
    Recorded Proactive HA hardware degradation signal and automated quarantine/evacuation action.
    """

    __tablename__ = "proactive_health_events"
    __table_args__ = (
        CheckConstraint(
            "signal_source IN ('agent_smart', 'agent_memory', 'host_error', 'manual')",
            name="signal_source_known",
        ),
        CheckConstraint("severity IN ('warning', 'critical')", name="severity_known"),
        CheckConstraint("action_taken IN ('none', 'quarantined', 'evacuated')", name="action_taken_known"),
        Index("ix_proactive_health_events_cluster", "cluster_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    signal_source: Mapped[str] = mapped_column(String)
    severity: Mapped[str] = mapped_column(String)
    summary: Mapped[str] = mapped_column(String)
    action_taken: Mapped[str] = mapped_column(String, default="none", server_default="none")
    evacuated_vms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class KmsKey(Base):
    """
    Managed encryption key (KEK/DEK metadata and wrapped secret) backing libvirt disk secrets.
    """

    __tablename__ = "kms_keys"
    __table_args__ = (
        UniqueConstraint("name", name="uq_kms_keys_name"),
        UniqueConstraint("libvirt_secret_uuid", name="uq_kms_keys_secret_uuid"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("provider IN ('local_kms', 'kmip', 'vault')", name="provider_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    name: Mapped[str] = mapped_column(String)
    provider: Mapped[str] = mapped_column(String, default="local_kms", server_default="local_kms")
    key_alias: Mapped[str] = mapped_column(String)
    cipher: Mapped[str] = mapped_column(String, default="aes-256-xts", server_default="aes-256-xts")
    wrapped_dek_b64: Mapped[str] = mapped_column(String)
    key_fingerprint: Mapped[str] = mapped_column(String)
    libvirt_secret_uuid: Mapped[UUID] = mapped_column(default=uuid.uuid7)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class DiskEncryptionBinding(Base):
    """
    Associates a virtual disk with its KMS encryption key and LUKS/qcow2 cipher profile.
    """

    __tablename__ = "disk_encryption_bindings"
    __table_args__ = (
        UniqueConstraint("disk_id", name="uq_disk_encryption_disk"),
        CheckConstraint("format IN ('qcow', 'luks', 'luks2')", name="format_known"),
        Index("ix_disk_encryption_project", "project_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    disk_id: Mapped[UUID] = mapped_column(ForeignKey("virtual_disks.id", ondelete="CASCADE"))
    kms_key_id: Mapped[UUID] = mapped_column(ForeignKey("kms_keys.id", ondelete="RESTRICT"))
    format: Mapped[str] = mapped_column(String, default="luks", server_default="luks")
    cipher: Mapped[str] = mapped_column(String, default="aes-256-xts", server_default="aes-256-xts")
    synced_nodes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class FederationSite(Base):
    """
    Peer control-plane site or witness participating in multi-site Virtbyte federation.
    """

    __tablename__ = "federation_sites"
    __table_args__ = (
        UniqueConstraint("name", name="uq_federation_sites_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("role IN ('primary', 'secondary', 'witness')", name="role_known"),
        CheckConstraint("status IN ('ONLINE', 'DEGRADED', 'OFFLINE', 'STANDBY')", name="status_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, default="secondary", server_default="secondary")
    region: Mapped[str] = mapped_column(String)
    api_url: Mapped[str] = mapped_column(String)
    is_self: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String, default="ONLINE", server_default="ONLINE")
    sync_lag_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cluster_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    vm_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
