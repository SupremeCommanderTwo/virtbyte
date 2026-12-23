"""
Monitoring telemetry, threshold alarms, log search, and capacity forecast schemas.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.operations_ha import CapacityForecast
from virtbyte_backend.models import AlarmEvent, AlarmRule, MetricSample
from virtbyte_backend.schemas.common import unix_ms

__all__ = [
    "AlarmEventView",
    "AlarmRuleCreate",
    "AlarmRuleView",
    "AlarmTestResult",
    "CapacityForecastView",
    "LogSearchEntryView",
    "MetricSampleCreate",
    "MetricSampleView",
]


class MetricSampleCreate(BaseModel):
    """
    Record one CPU/memory/disk/network telemetry sample for a node or VM.
    """

    model_config = ConfigDict(extra="forbid")

    target_kind: Literal["node", "vm"]
    target_id: UUID
    cpu_percent: float = Field(ge=0.0, le=100.0)
    memory_used_bytes: int = Field(ge=0)
    memory_total_bytes: int = Field(ge=0)
    disk_read_bytes: int = Field(default=0, ge=0)
    disk_write_bytes: int = Field(default=0, ge=0)
    net_rx_bytes: int = Field(default=0, ge=0)
    net_tx_bytes: int = Field(default=0, ge=0)


class MetricSampleView(BaseModel):
    """
    Time-series metric point emitted for charts.
    """

    id: UUID
    target_kind: str
    target_id: UUID
    sampled_at: datetime
    sampled_at_unix_ms: int
    cpu_percent: float
    memory_used_bytes: int
    memory_total_bytes: int
    disk_read_bytes: int
    disk_write_bytes: int
    net_rx_bytes: int
    net_tx_bytes: int

    @classmethod
    def of(cls, sample: MetricSample) -> MetricSampleView:
        """
        Build API view from a ``MetricSample`` ORM row.

        :param sample: metric sample row.
        :return: API view from a ``MetricSample`` ORM row.
        """
        return cls(
            id=sample.id,
            target_kind=sample.target_kind,
            target_id=sample.target_id,
            sampled_at=sample.sampled_at,
            sampled_at_unix_ms=unix_ms(sample.sampled_at),
            cpu_percent=sample.cpu_percent,
            memory_used_bytes=sample.memory_used_bytes,
            memory_total_bytes=sample.memory_total_bytes,
            disk_read_bytes=sample.disk_read_bytes,
            disk_write_bytes=sample.disk_write_bytes,
            net_rx_bytes=sample.net_rx_bytes,
            net_tx_bytes=sample.net_tx_bytes,
        )


class AlarmRuleCreate(BaseModel):
    """
    Define a threshold alarm rule with optional webhook and/or email notifications.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID | None = None
    name: str = Field(min_length=1, max_length=128)
    target_kind: Literal["node", "vm"]
    target_id: UUID | None = None
    metric: Literal["cpu_percent", "memory_percent", "disk_bytes", "net_bytes"]
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float = Field(ge=0.0)
    enabled: bool = True
    webhook_url: str | None = Field(default=None, max_length=512)
    webhook_secret: str | None = Field(default=None, max_length=256)
    notify_email: str | None = Field(default=None, max_length=256)
    cooldown_seconds: int = Field(default=0, ge=0, le=86400)


class AlarmRuleView(BaseModel):
    """
    Configured threshold alarm rule.
    """

    id: UUID
    project_id: UUID | None
    name: str
    target_kind: str
    target_id: UUID | None
    metric: str
    operator: str
    threshold: float
    enabled: bool
    webhook_url: str | None
    has_webhook_secret: bool = False
    notify_email: str | None
    cooldown_seconds: int = 0
    created_at_unix_ms: int

    @classmethod
    def of(cls, rule: AlarmRule) -> AlarmRuleView:
        """
        Build API view from ``AlarmRule``.

        :param rule: alarm rule row.
        :return: API view from ``AlarmRule``.
        """
        return cls(
            id=rule.id,
            project_id=rule.project_id,
            name=rule.name,
            target_kind=rule.target_kind,
            target_id=rule.target_id,
            metric=rule.metric,
            operator=rule.operator,
            threshold=rule.threshold,
            enabled=rule.enabled,
            webhook_url=rule.webhook_url,
            has_webhook_secret=bool(rule.webhook_secret),
            notify_email=rule.notify_email,
            cooldown_seconds=rule.cooldown_seconds,
            created_at_unix_ms=unix_ms(rule.created_at),
        )


class AlarmTestResult(BaseModel):
    """
    Result of sending a synthetic test notification for an alarm rule.
    """

    rule_id: UUID
    notification_status: str
    tested_at_unix_ms: int


class AlarmEventView(BaseModel):
    """
    Recorded alarm trigger or resolution event.
    """

    id: UUID
    rule_id: UUID
    target_kind: str
    target_id: UUID
    observed_value: float
    threshold: float
    state: str
    notification_status: str
    message: str
    triggered_at_unix_ms: int
    resolved_at_unix_ms: int | None

    @classmethod
    def of(cls, event: AlarmEvent) -> AlarmEventView:
        """
        Build API view from ``AlarmEvent``.

        :param event: alarm event row.
        :return: API view from ``AlarmEvent``.
        """
        return cls(
            id=event.id,
            rule_id=event.rule_id,
            target_kind=event.target_kind,
            target_id=event.target_id,
            observed_value=event.observed_value,
            threshold=event.threshold,
            state=event.state,
            notification_status=event.notification_status,
            message=event.message,
            triggered_at_unix_ms=unix_ms(event.triggered_at),
            resolved_at_unix_ms=unix_ms(event.resolved_at) if event.resolved_at else None,
        )


class LogSearchEntryView(BaseModel):
    """
    Search result uniting compute and infrastructure log/event streams.
    """

    source: str
    id: UUID
    action: str
    actor: str
    summary: str
    recorded_at_unix_ms: int


class CapacityForecastView(BaseModel):
    """
    Cluster capacity planning summary and saturation indicator.
    """

    total_cpus: int
    reserved_vcpus: int
    total_memory_bytes: int
    reserved_memory_bytes: int
    avg_cpu_utilization_pct: float
    avg_memory_utilization_pct: float
    estimated_remaining_small_vms: int
    saturation_status: str

    @classmethod
    def of(cls, forecast: CapacityForecast) -> CapacityForecastView:
        """
        Build API view from domain ``CapacityForecast``.

        :param forecast: calculated forecast.
        :return: API view from domain ``CapacityForecast``.
        """
        return cls(
            total_cpus=forecast.total_cpus,
            reserved_vcpus=forecast.reserved_vcpus,
            total_memory_bytes=forecast.total_memory_bytes,
            reserved_memory_bytes=forecast.reserved_memory_bytes,
            avg_cpu_utilization_pct=forecast.avg_cpu_utilization_pct,
            avg_memory_utilization_pct=forecast.avg_memory_utilization_pct,
            estimated_remaining_small_vms=forecast.estimated_remaining_small_vms,
            saturation_status=forecast.saturation_status,
        )
