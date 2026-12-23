"""
Pydantic v2 API schemas for Proactive HA health events, DPM host power states, and recommendations.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import DpmRecommendation, HostPowerState, ProactiveHealthEvent

__all__ = [
    "DpmEvaluateResult",
    "DpmRecommendationView",
    "HostPowerStateView",
    "ProactiveHealthEventView",
    "ProactiveHealthSignalRequest",
]


class _Strict(BaseModel):
    """
    Base API model rejecting unknown fields.
    """

    model_config = ConfigDict(extra="forbid")


class ProactiveHealthSignalRequest(_Strict):
    """
    Report a host hardware/SMART/memory health degradation signal for Proactive HA evaluation.
    """

    node_id: UUID
    signal_source: Literal["agent_smart", "agent_memory", "host_error", "manual"] = "manual"
    severity: Literal["warning", "critical"] = "critical"
    summary: str = Field(min_length=1, max_length=256)


class ProactiveHealthEventView(BaseModel):
    """
    Serialized Proactive HA event with resulting quarantine or VM evacuation outcome.
    """

    id: UUID
    cluster_id: UUID
    node_id: UUID
    node_name: str
    signal_source: str
    severity: str
    summary: str
    action_taken: str
    evacuated_vms: int
    created_at: datetime

    @classmethod
    def of(cls, event: ProactiveHealthEvent, node_name: str) -> ProactiveHealthEventView:
        """
        Build ``ProactiveHealthEventView`` from ORM row.

        :param event: health event ORM row.
        :param node_name: resolved host name.
        :return: ``ProactiveHealthEventView`` from ORM row.
        """
        return cls(
            id=event.id,
            cluster_id=event.cluster_id,
            node_id=event.node_id,
            node_name=node_name,
            signal_source=event.signal_source,
            severity=event.severity,
            summary=event.summary,
            action_taken=event.action_taken,
            evacuated_vms=event.evacuated_vms,
            created_at=event.created_at,
        )


class HostPowerStateView(BaseModel):
    """
    Serialized DPM power state row merged with node maintenance and connectivity info.
    """

    node_id: UUID
    node_name: str
    maintenance: bool
    power_state: str
    wake_mac: str | None
    last_reason: str | None
    last_transition_at: datetime | None

    @classmethod
    def build(
        cls, *, node_id: UUID, node_name: str, maintenance: bool, row: HostPowerState | None
    ) -> HostPowerStateView:
        """
        Combine node identity with stored ``HostPowerState`` (defaults to ``active``).

        :param node_id: cluster node UUID.
        :param node_name: node hostname.
        :param maintenance: whether node is in maintenance mode.
        :param row: optional stored power-state row.
        """
        return cls(
            node_id=node_id,
            node_name=node_name,
            maintenance=maintenance,
            power_state=row.power_state if row is not None else "active",
            wake_mac=row.wake_mac if row is not None else None,
            last_reason=row.last_reason if row is not None else None,
            last_transition_at=row.last_transition_at if row is not None else None,
        )


class DpmRecommendationView(BaseModel):
    """
    Serialized DPM standby or wake recommendation.
    """

    id: UUID
    cluster_id: UUID
    node_id: UUID
    node_name: str
    action: str
    status: str
    reason: str
    cluster_load_percent: int
    migrations_planned: int
    created_at: datetime
    applied_at: datetime | None

    @classmethod
    def of(cls, rec: DpmRecommendation, node_name: str) -> DpmRecommendationView:
        """
        Build ``DpmRecommendationView`` from ORM row.

        :param rec: recommendation ORM row.
        :param node_name: target node hostname.
        :return: ``DpmRecommendationView`` from ORM row.
        """
        return cls(
            id=rec.id,
            cluster_id=rec.cluster_id,
            node_id=rec.node_id,
            node_name=node_name,
            action=rec.action,
            status=rec.status,
            reason=rec.reason,
            cluster_load_percent=rec.cluster_load_percent,
            migrations_planned=rec.migrations_planned,
            created_at=rec.created_at,
            applied_at=rec.applied_at,
        )


class DpmEvaluateResult(BaseModel):
    """
    Outcome of evaluating cluster load against DPM standby/wake thresholds.
    """

    cluster_id: UUID
    cluster_load_percent: int
    recommendations: list[DpmRecommendationView]
