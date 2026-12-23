"""
Request and response schemas for Live Migration (Slice 29), HA/DRS (Slice 30) and Fault Tolerance (Slice 31).
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

__all__ = [
    "AffinityRuleCreate",
    "AffinityRuleView",
    "ClusterResiliencePolicyUpdate",
    "ClusterResiliencePolicyView",
    "DrsEvaluateResult",
    "DrsRecommendationView",
    "FaultToleranceEnableRequest",
    "FaultToleranceFailoverRequest",
    "FaultTolerancePairView",
    "HaFailoverEventView",
    "HaFailoverTriggerRequest",
    "LiveMigrateRequest",
    "MigrationOperationView",
    "ResourcePoolCreate",
    "ResourcePoolView",
]


class _Schema(BaseModel):
    """
    Base API schema rejecting unexpected fields.
    """

    model_config = ConfigDict(extra="forbid")


class LiveMigrateRequest(_Schema):
    """
    Request to live-migrate a running VM onto another cluster node.
    """

    target_node_id: UUID
    expected_generation: Annotated[int, Field(ge=1)]
    bandwidth_mbps: Annotated[int, Field(ge=0, le=100_000)] = 0
    max_downtime_ms: Annotated[int, Field(ge=10, le=60_000)] = 300
    post_copy: bool = False
    auto_converge: bool = True
    encrypted: bool = True
    require_shared_storage: bool = True
    dry_run: bool = False


class MigrationOperationView(BaseModel):
    """
    Status view of one VM live/offline migration operation.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vm_id: UUID
    project_id: UUID
    source_node_id: UUID
    target_node_id: UUID
    task_id: UUID | None
    mode: str
    state: str
    bandwidth_mbps: int
    max_downtime_ms: int
    post_copy: bool
    auto_converge: bool
    encrypted: bool
    shared_storage_verified: bool
    progress_percent: int
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None


class ClusterResiliencePolicyUpdate(_Schema):
    """
    Update cluster-wide HA failover and DRS load balancing policy.
    """

    ha_enabled: bool = False
    host_monitoring_enabled: bool = True
    admission_control_percent: Annotated[int, Field(ge=0, le=90)] = 25
    restart_priority: Literal["low", "medium", "high"] = "medium"
    fencing_mode: Literal["watchdog", "power_cycle", "shutdown", "manual"] = "shutdown"
    drs_enabled: bool = False
    drs_mode: Literal["manual", "partially_automated", "fully_automated"] = "manual"
    drs_migration_threshold: Annotated[int, Field(ge=1, le=5)] = 3
    target_imbalance_percent: Annotated[int, Field(ge=1, le=95)] = 15
    proactive_ha_enabled: bool = False
    proactive_ha_mode: Literal["quarantine", "evacuate"] = "evacuate"
    dpm_enabled: bool = False
    dpm_mode: Literal["manual", "automated"] = "manual"
    dpm_min_active_hosts: Annotated[int, Field(ge=1, le=64)] = 1
    dpm_utilization_low_percent: Annotated[int, Field(ge=5, le=70)] = 25
    dpm_utilization_high_percent: Annotated[int, Field(ge=50, le=95)] = 75


class ClusterResiliencePolicyView(BaseModel):
    """
    Active cluster HA & DRS configuration view.
    """

    model_config = ConfigDict(from_attributes=True)

    cluster_id: UUID
    ha_enabled: bool
    host_monitoring_enabled: bool
    admission_control_percent: int
    restart_priority: str
    fencing_mode: str
    drs_enabled: bool
    drs_mode: str
    drs_migration_threshold: int
    target_imbalance_percent: int
    proactive_ha_enabled: bool
    proactive_ha_mode: str
    dpm_enabled: bool
    dpm_mode: str
    dpm_min_active_hosts: int
    dpm_utilization_low_percent: int
    dpm_utilization_high_percent: int
    updated_at: datetime


class ResourcePoolCreate(_Schema):
    """
    Create a CPU/memory resource pool within a cluster.
    """

    name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    project_id: UUID | None = None
    cpu_shares: Annotated[int, Field(ge=100, le=100_000)] = 1000
    cpu_reservation_cores: Annotated[int, Field(ge=0, le=4096)] = 0
    cpu_limit_cores: Annotated[int, Field(ge=1, le=4096)] | None = None
    memory_shares: Annotated[int, Field(ge=100, le=100_000)] = 1000
    memory_reservation_mb: Annotated[int, Field(ge=0, le=16_777_216)] = 0
    memory_limit_mb: Annotated[int, Field(ge=64, le=16_777_216)] | None = None


class ResourcePoolView(BaseModel):
    """
    Cluster resource pool specification.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    cluster_id: UUID
    project_id: UUID | None
    name: str
    cpu_shares: int
    cpu_reservation_cores: int
    cpu_limit_cores: int | None
    memory_shares: int
    memory_reservation_mb: int
    memory_limit_mb: int | None
    created_at: datetime


class AffinityRuleCreate(_Schema):
    """
    Create a VM/Host affinity or anti-affinity rule evaluated by HA and DRS.
    """

    name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    rule_type: Literal["vm_affinity", "vm_anti_affinity", "vm_to_host_should", "vm_to_host_must"]
    enabled: bool = True
    vm_ids: list[UUID] = Field(min_length=1, max_length=64)
    node_ids: list[UUID] = Field(default_factory=list, max_length=64)


class AffinityRuleView(BaseModel):
    """
    Configured VM/Host placement affinity rule.
    """

    id: UUID
    cluster_id: UUID
    name: str
    rule_type: str
    enabled: bool
    vm_ids: list[UUID]
    node_ids: list[UUID]
    created_at: datetime


class HaFailoverTriggerRequest(_Schema):
    """
    Trigger HA failure handling and guest restart planning for an unreachable or fenced node.
    """

    failed_node_id: UUID
    reason: Annotated[str, StringConstraints(min_length=1, max_length=256)] = "host health check lost"
    dry_run: bool = False


class HaFailoverEventView(BaseModel):
    """
    Recorded HA failover evaluation, fencing verdict and guest restarts.
    """

    id: UUID
    cluster_id: UUID
    failed_node_id: UUID
    fencing_state: str
    restarted_vm_ids: list[UUID]
    skipped_vm_ids: list[UUID]
    placements: dict[str, str]
    reason: str
    created_at: datetime
    completed_at: datetime | None


class DrsRecommendationView(BaseModel):
    """
    Proposed or applied DRS rebalance migration.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    cluster_id: UUID
    vm_id: UUID
    source_node_id: UUID
    target_node_id: UUID
    reason: str
    imbalance_before: float
    imbalance_after: float
    status: str
    migration_id: UUID | None
    created_at: datetime
    applied_at: datetime | None


class DrsEvaluateResult(BaseModel):
    """
    Outcome of evaluating DRS balance across cluster nodes.
    """

    cluster_id: UUID
    current_imbalance_percent: float
    recommendations: list[DrsRecommendationView]


class FaultToleranceEnableRequest(_Schema):
    """
    Request to pair a VM with a lockstep secondary node (experimental QEMU COLO).
    """

    secondary_node_id: UUID
    expected_generation: Annotated[int, Field(ge=1)]
    checkpoint_interval_ms: Annotated[int, Field(ge=50, le=10_000)] = 250
    replication_port: Annotated[int, Field(ge=1024, le=65_535)] = 9000
    experimental_colo: bool = True


class FaultToleranceFailoverRequest(_Schema):
    """
    Promote a Fault Tolerance secondary node to active primary.
    """

    expected_generation: Annotated[int, Field(ge=1)]


class FaultTolerancePairView(BaseModel):
    """
    Fault Tolerance lockstep secondary pairing status.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vm_id: UUID
    project_id: UUID
    cluster_id: UUID
    primary_node_id: UUID
    secondary_node_id: UUID
    mode: str
    checkpoint_interval_ms: int
    replication_port: int
    state: str
    error_message: str | None
    created_at: datetime
    updated_at: datetime
