"""
ORM models for Live Migration (Slice 29), Cluster HA & DRS (Slice 30), and Fault Tolerance (Slice 31).
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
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
    "AffinityRule",
    "ClusterResiliencePolicy",
    "DrsRecommendation",
    "FaultTolerancePair",
    "HaFailoverEvent",
    "MigrationOperation",
    "ResourcePool",
]


class MigrationOperation(Base):
    """
    A tracked live or cold VM migration between cluster nodes (Slice 29).
    """

    __tablename__ = "migration_operations"
    __table_args__ = (
        CheckConstraint("mode IN ('live', 'offline')", name="mode_known"),
        CheckConstraint(
            "state IN ('planned', 'preparing', 'transferring', 'completed', 'failed', 'aborted')",
            name="state_known",
        ),
        CheckConstraint("progress_percent BETWEEN 0 AND 100", name="progress_range"),
        Index("ix_migration_operations_vm", "vm_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    vm_id: Mapped[UUID] = mapped_column(ForeignKey("managed_vms.id", ondelete="CASCADE"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    source_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    target_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("operation_tasks.id", ondelete="SET NULL"), default=None)
    mode: Mapped[str] = mapped_column(String, default="live", server_default="live")
    state: Mapped[str] = mapped_column(String, default="planned", server_default="planned")
    bandwidth_mbps: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_downtime_ms: Mapped[int] = mapped_column(Integer, default=300, server_default="300")
    post_copy: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    auto_converge: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    encrypted: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    shared_storage_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    progress_percent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_message: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ClusterResiliencePolicy(Base):
    """
    Per-cluster High Availability (HA) and Distributed Resource Scheduler (DRS) configuration (Slice 30).
    """

    __tablename__ = "cluster_resilience_policies"
    __table_args__ = (
        UniqueConstraint("cluster_id", name="uq_cluster_resilience_cluster"),
        CheckConstraint("admission_control_percent BETWEEN 0 AND 90", name="admission_range"),
        CheckConstraint("restart_priority IN ('low', 'medium', 'high')", name="restart_priority_known"),
        CheckConstraint("fencing_mode IN ('watchdog', 'power_cycle', 'shutdown', 'manual')", name="fencing_known"),
        CheckConstraint("drs_mode IN ('manual', 'partially_automated', 'fully_automated')", name="drs_mode_known"),
        CheckConstraint("drs_migration_threshold BETWEEN 1 AND 5", name="drs_threshold_range"),
        CheckConstraint("proactive_ha_mode IN ('quarantine', 'evacuate')", name="proactive_ha_mode_known"),
        CheckConstraint("dpm_mode IN ('manual', 'automated')", name="dpm_mode_known"),
        CheckConstraint("dpm_min_active_hosts BETWEEN 1 AND 64", name="dpm_min_hosts_range"),
        CheckConstraint("dpm_utilization_low_percent BETWEEN 5 AND 70", name="dpm_low_range"),
        CheckConstraint("dpm_utilization_high_percent BETWEEN 50 AND 95", name="dpm_high_range"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    ha_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    host_monitoring_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    admission_control_percent: Mapped[int] = mapped_column(Integer, default=25, server_default="25")
    restart_priority: Mapped[str] = mapped_column(String, default="medium", server_default="medium")
    fencing_mode: Mapped[str] = mapped_column(String, default="shutdown", server_default="shutdown")
    drs_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    drs_mode: Mapped[str] = mapped_column(String, default="manual", server_default="manual")
    drs_migration_threshold: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    target_imbalance_percent: Mapped[int] = mapped_column(Integer, default=15, server_default="15")
    proactive_ha_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    proactive_ha_mode: Mapped[str] = mapped_column(String, default="evacuate", server_default="evacuate")
    dpm_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    dpm_mode: Mapped[str] = mapped_column(String, default="manual", server_default="manual")
    dpm_min_active_hosts: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    dpm_utilization_low_percent: Mapped[int] = mapped_column(Integer, default=25, server_default="25")
    dpm_utilization_high_percent: Mapped[int] = mapped_column(Integer, default=75, server_default="75")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResourcePool(Base):
    """
    Hierarchical CPU & memory shares, reservations and limits within a cluster (Slice 30).
    """

    __tablename__ = "resource_pools"
    __table_args__ = (
        UniqueConstraint("cluster_id", "name", name="uq_resource_pools_cluster_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("cpu_shares BETWEEN 100 AND 100000", name="cpu_shares_range"),
        CheckConstraint("memory_shares BETWEEN 100 AND 100000", name="memory_shares_range"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), default=None)
    name: Mapped[str] = mapped_column(String)
    cpu_shares: Mapped[int] = mapped_column(Integer, default=1000, server_default="1000")
    cpu_reservation_cores: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cpu_limit_cores: Mapped[int | None] = mapped_column(Integer, default=None)
    memory_shares: Mapped[int] = mapped_column(Integer, default=1000, server_default="1000")
    memory_reservation_mb: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    memory_limit_mb: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AffinityRule(Base):
    """
    VM-VM and VM-Host placement affinity/anti-affinity rule evaluated by DRS and HA (Slice 30).
    """

    __tablename__ = "affinity_rules"
    __table_args__ = (
        UniqueConstraint("cluster_id", "name", name="uq_affinity_rules_cluster_name"),
        CheckConstraint(
            "rule_type IN ('vm_affinity', 'vm_anti_affinity', 'vm_to_host_should', 'vm_to_host_must')",
            name="rule_type_known",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    rule_type: Mapped[str] = mapped_column(String)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    vm_ids_json: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    node_ids_json: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HaFailoverEvent(Base):
    """
    Audit log of a host failure detection, fencing action and guest restart decisions (Slice 30).
    """

    __tablename__ = "ha_failover_events"
    __table_args__ = (
        CheckConstraint("fencing_state IN ('pending', 'fenced', 'skipped', 'failed')", name="fencing_state_known"),
        Index("ix_ha_failover_events_cluster", "cluster_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    failed_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    fencing_state: Mapped[str] = mapped_column(String, default="pending", server_default="pending")
    restarted_vm_ids_json: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    skipped_vm_ids_json: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    placements_json: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class DrsRecommendation(Base):
    """
    A proposed or applied DRS rebalance migration within a cluster (Slice 30).
    """

    __tablename__ = "drs_recommendations"
    __table_args__ = (
        CheckConstraint("status IN ('proposed', 'applied', 'dismissed')", name="status_known"),
        Index("ix_drs_recommendations_cluster", "cluster_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    vm_id: Mapped[UUID] = mapped_column(ForeignKey("managed_vms.id", ondelete="CASCADE"))
    source_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    target_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    reason: Mapped[str] = mapped_column(String)
    imbalance_before: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    imbalance_after: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    status: Mapped[str] = mapped_column(String, default="proposed", server_default="proposed")
    migration_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("migration_operations.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class FaultTolerancePair(Base):
    """
    Experimental QEMU COLO lockstep primary/secondary FT pairing for a protected VM (Slice 31).
    """

    __tablename__ = "fault_tolerance_pairs"
    __table_args__ = (
        UniqueConstraint("vm_id", name="uq_fault_tolerance_vm"),
        CheckConstraint("mode IN ('colo_lockstep')", name="mode_known"),
        CheckConstraint(
            "state IN ('disabled', 'syncing', 'protected', 'degraded', 'failed_over')",
            name="state_known",
        ),
        CheckConstraint("checkpoint_interval_ms BETWEEN 50 AND 10000", name="interval_range"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    vm_id: Mapped[UUID] = mapped_column(ForeignKey("managed_vms.id", ondelete="CASCADE"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    primary_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    secondary_node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    mode: Mapped[str] = mapped_column(String, default="colo_lockstep", server_default="colo_lockstep")
    checkpoint_interval_ms: Mapped[int] = mapped_column(Integer, default=250, server_default="250")
    replication_port: Mapped[int] = mapped_column(Integer, default=9000, server_default="9000")
    state: Mapped[str] = mapped_column(String, default="syncing", server_default="syncing")
    error_message: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
