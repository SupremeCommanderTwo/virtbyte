"""
Schemas for datastore clusters, SDRS balancing, policy compliance, live Storage vMotion, QoS, and reclamation.
"""

from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import ManagedVm, SdrsRecommendation, StoragePool, VirtualDisk
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_contracts.storage import StoragePoolKind

__all__ = [
    "DatastoreClusterCreate",
    "DatastoreClusterView",
    "DatastoreMemberPoolView",
    "DatastoreMemberUpsert",
    "DiskComplianceView",
    "DiskLiveMoveRequest",
    "DiskQosUpdateRequest",
    "DiskReclaimRequest",
    "SdrsEvaluateResult",
    "SdrsRecommendationView",
    "StorageAffinityRuleCreate",
    "StorageAffinityRuleView",
    "StorageComplianceSummary",
    "StorageSourceDiscoverRequest",
]

type SdrsMode = Literal["manual", "automated"]
type StorageAffinityKind = Literal["vmdk_anti_affinity", "vm_anti_affinity"]


class _StrictBody(BaseModel):
    """
    Base strict request body rejecting unknown fields.
    """

    model_config = ConfigDict(extra="forbid")


class DatastoreClusterCreate(_StrictBody):
    """
    Create a logical datastore cluster with Storage DRS settings.
    """

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
    cluster_id: UUID | None = None
    description: str = Field(default="", max_length=256)
    sdrs_enabled: bool = True
    sdrs_mode: SdrsMode = "manual"
    space_utilization_threshold_pct: int = Field(default=80, ge=50, le=99)
    max_imbalance_pct: int = Field(default=15, ge=1, le=50)
    default_policy_id: UUID | None = None


class DatastoreMemberUpsert(_StrictBody):
    """
    Add a storage pool to a datastore cluster or toggle its maintenance mode / weight.
    """

    pool_id: UUID
    maintenance_mode: bool = False
    weight: int = Field(default=100, ge=1, le=1000)


class DatastoreMemberPoolView(BaseModel):
    """
    Datastore cluster member pool with live capacity and utilization percentage.
    """

    id: UUID
    pool_id: UUID
    node_id: UUID
    pool_name: str
    pool_type: str
    capacity_bytes: int
    available_bytes: int
    utilization_pct: float
    maintenance_mode: bool
    weight: int


class StorageAffinityRuleCreate(_StrictBody):
    """
    Create a storage anti-affinity rule inside a datastore cluster.
    """

    name: str = Field(min_length=1, max_length=64)
    rule_type: StorageAffinityKind
    vm_ids: list[UUID] = Field(min_length=1, max_length=32)
    enabled: bool = True


class StorageAffinityRuleView(BaseModel):
    """
    Configured storage placement rule inside a datastore cluster.
    """

    id: UUID
    datastore_cluster_id: UUID
    name: str
    rule_type: str
    vm_ids: list[UUID]
    enabled: bool
    created_at_unix_ms: int


class SdrsRecommendationView(BaseModel):
    """
    SDRS relocation recommendation generated from utilization, maintenance, or affinity checks.
    """

    id: UUID
    datastore_cluster_id: UUID
    disk_id: UUID
    vm_id: UUID
    volume_name: str | None = None
    vm_name: str | None = None
    source_pool_id: UUID
    source_pool_name: str | None = None
    target_pool_id: UUID
    target_pool_name: str | None = None
    reason: str
    source_util_pct: float
    target_util_pct: float
    status: str
    task_id: UUID | None
    created_at_unix_ms: int
    resolved_at_unix_ms: int | None = None


class DatastoreClusterView(BaseModel):
    """
    Datastore cluster summary including member pools, affinity rules, and aggregate utilization.
    """

    id: UUID
    cluster_id: UUID | None
    name: str
    description: str
    sdrs_enabled: bool
    sdrs_mode: str
    space_utilization_threshold_pct: int
    max_imbalance_pct: int
    default_policy_id: UUID | None
    total_capacity_bytes: int
    total_available_bytes: int
    utilization_pct: float
    imbalance_pct: float
    members: list[DatastoreMemberPoolView]
    affinity_rules: list[StorageAffinityRuleView]
    pending_recommendations: int
    created_at_unix_ms: int


class SdrsEvaluateResult(BaseModel):
    """
    Outcome of an SDRS evaluation run on a datastore cluster.
    """

    datastore_cluster_id: UUID
    imbalance_pct: float
    generated: int
    recommendations: list[SdrsRecommendationView]


class DiskComplianceView(BaseModel):
    """
    Compliance check result for a single virtual disk against its effective storage policy.
    """

    disk_id: UUID
    vm_id: UUID
    vm_name: str
    pool_id: UUID
    pool_name: str
    pool_type: str
    policy_id: UUID
    policy_name: str
    compliant: bool
    reasons: list[str]


class StorageComplianceSummary(BaseModel):
    """
    Aggregate storage policy compliance report across scanned virtual disks.
    """

    total_checked: int
    compliant_count: int
    drifted_count: int
    items: list[DiskComplianceView]


class DiskLiveMoveRequest(_StrictBody):
    """
    Move a running or stopped VM disk onto another storage pool on the host (Storage vMotion).
    """

    target_pool_id: UUID
    expected_generation: int = Field(ge=1)


class DiskQosUpdateRequest(_StrictBody):
    """
    Set per-disk IOPS/bandwidth QoS caps and optional bound storage policy.
    """

    storage_policy_id: UUID | None = None
    read_iops_sec: int | None = Field(default=None, ge=0, le=1_000_000)
    write_iops_sec: int | None = Field(default=None, ge=0, le=1_000_000)
    read_bytes_sec: int | None = Field(default=None, ge=0, le=10_000_000_000)
    write_bytes_sec: int | None = Field(default=None, ge=0, le=10_000_000_000)
    thin_provisioned: bool | None = None


class DiskReclaimRequest(_StrictBody):
    """
    Reclaim unused blocks inside a running guest filesystem via TRIM/UNMAP.
    """

    mount_point: str | None = Field(default=None, min_length=1, max_length=255)
    minimum_bytes: int = Field(default=0, ge=0)


class StorageSourceDiscoverRequest(_StrictBody):
    """
    Probe a host node for discoverable NFS exports, iSCSI IQNs, or LVM volume groups.
    """

    node_id: UUID
    pool_type: StoragePoolKind
    source_host: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    source_port: int | None = Field(default=None, ge=1, le=65535)


def recommendation_to_view(
    row: SdrsRecommendation,
    disk: VirtualDisk | None,
    vm: ManagedVm | None,
    pools: Mapping[UUID, StoragePool],
) -> SdrsRecommendationView:
    """
    Convert a recommendation with resolved disk, VM and pool names into an API view.

    :param row: recommendation ORM row.
    :param disk: resolved virtual disk.
    :param vm: resolved managed VM.
    :param pools: source and target pool records indexed by ID.
    """
    source = pools.get(row.source_pool_id)
    target = pools.get(row.target_pool_id)
    return SdrsRecommendationView(
        id=row.id,
        datastore_cluster_id=row.datastore_cluster_id,
        disk_id=row.disk_id,
        vm_id=row.vm_id,
        volume_name=disk.volume_name if disk is not None else None,
        vm_name=(vm.display_name or vm.name) if vm is not None else None,
        source_pool_id=row.source_pool_id,
        source_pool_name=source.name if source is not None else None,
        target_pool_id=row.target_pool_id,
        target_pool_name=target.name if target is not None else None,
        reason=row.reason,
        source_util_pct=row.source_util_pct,
        target_util_pct=row.target_util_pct,
        status=row.status,
        task_id=row.task_id,
        created_at_unix_ms=unix_ms(row.created_at),
        resolved_at_unix_ms=unix_ms(row.resolved_at) if row.resolved_at is not None else None,
    )
