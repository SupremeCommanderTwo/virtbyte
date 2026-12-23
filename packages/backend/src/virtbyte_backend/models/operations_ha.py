"""
Models for Slice 23 (Monitoring), Slice 24 (Automation), and Slice 28 (Control Plane HA).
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
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = [
    "AlarmEvent",
    "AlarmRule",
    "ApiToken",
    "BackendReplica",
    "HaLease",
    "MetricSample",
    "ResourceProfile",
    "ScheduledTask",
]

SHA256_BYTES: Final[int] = 32


class MetricSample(Base):
    """
    Time-series CPU, memory, disk and network sample for a node or managed VM.
    """

    __tablename__ = "metric_samples"
    __table_args__ = (
        CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
        Index("ix_metric_samples_target_time", "target_kind", "target_id", "sampled_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    target_kind: Mapped[str] = mapped_column(String)
    target_id: Mapped[UUID] = mapped_column()
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    memory_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    memory_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    disk_read_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    disk_write_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    net_rx_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    net_tx_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class AlarmRule(Base):
    """
    Threshold alarm rule evaluated against recent metric samples with optional email/webhook notification.
    """

    __tablename__ = "alarm_rules"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
        CheckConstraint("metric IN ('cpu_percent', 'memory_percent', 'disk_bytes', 'net_bytes')", name="metric_known"),
        CheckConstraint("operator IN ('gt', 'gte', 'lt', 'lte')", name="operator_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    name: Mapped[str] = mapped_column(String)
    target_kind: Mapped[str] = mapped_column(String)
    target_id: Mapped[UUID | None] = mapped_column(default=None)
    metric: Mapped[str] = mapped_column(String)
    operator: Mapped[str] = mapped_column(String)
    threshold: Mapped[float] = mapped_column(Float)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    webhook_url: Mapped[str | None] = mapped_column(String, default=None)
    webhook_secret: Mapped[str | None] = mapped_column(String, default=None)
    notify_email: Mapped[str | None] = mapped_column(String, default=None)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class AlarmEvent(Base):
    """
    Firing or resolved alert event recorded when an alarm rule triggers.
    """

    __tablename__ = "alarm_events"
    __table_args__ = (
        CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
        CheckConstraint("state IN ('FIRING', 'RESOLVED')", name="state_known"),
        Index("ix_alarm_events_rule_time", "rule_id", "triggered_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    rule_id: Mapped[UUID] = mapped_column(ForeignKey("alarm_rules.id", ondelete="CASCADE"))
    target_kind: Mapped[str] = mapped_column(String)
    target_id: Mapped[UUID] = mapped_column()
    observed_value: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String, default="FIRING")
    notification_status: Mapped[str] = mapped_column(String, default="none", server_default="none")
    message: Mapped[str] = mapped_column(String)
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ScheduledTask(Base):
    """
    Recurring automation schedule for power actions, snapshots, backups or metering samples.
    """

    __tablename__ = "scheduled_tasks"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("action IN ('start', 'shutdown', 'snapshot', 'backup', 'sample_usage')", name="action_known"),
        Index("ix_scheduled_tasks_due", "enabled", "next_run_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    vm_id: Mapped[UUID | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    cron_expr: Mapped[str] = mapped_column(String)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_status: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class ResourceProfile(Base):
    """
    Reusable VM sizing/hardware profile or host baseline configuration profile.
    """

    __tablename__ = "resource_profiles"
    __table_args__ = (
        CheckConstraint("kind IN ('vm', 'host')", name="kind_known"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    kind: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[str] = mapped_column(String, default="", server_default="")
    spec: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class ApiToken(Base):
    """
    Programmatic Bearer token for automation scripts, CLI and Terraform provider.
    """

    __tablename__ = "api_tokens"
    __table_args__ = (
        CheckConstraint(f"octet_length(token_hash) = {SHA256_BYTES}", name="hash_size"),
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    token_prefix: Mapped[str] = mapped_column(String)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("identity_users.id", ondelete="CASCADE"), default=None)
    platform_admin: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class HaLease(Base):
    """
    Leader election lease row coordinating background workers across multiple backend replicas.
    """

    __tablename__ = "ha_leases"

    role: Mapped[str] = mapped_column(String, primary_key=True)
    leader_id: Mapped[UUID] = mapped_column()
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    heartbeat_count: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")


class BackendReplica(Base):
    """
    Registered control-plane backend replica instance and its latest HA heartbeat.
    """

    __tablename__ = "backend_replicas"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    hostname: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String, default="0.1.0", server_default="0.1.0")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
