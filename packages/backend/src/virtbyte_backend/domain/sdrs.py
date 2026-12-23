"""
Pure Storage DRS (SDRS) data structures, utilization metrics, and datastore placement rules.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from virtbyte_backend.domain.storage_compliance import DiskComplianceResult, evaluate_disk_compliance

__all__ = [
    "AffinityRuleFact",
    "DiskComplianceResult",
    "DiskPlacement",
    "PlannedSdrsMove",
    "PoolMetrics",
    "PoolPlacementConstraints",
    "cluster_imbalance_pct",
    "evaluate_disk_compliance",
    "pick_best_pool_in_datastore_cluster",
    "pool_utilization_pct",
]

DEFAULT_POOL_UTILIZATION_PCT_RESERVED_BYTES: Final = 0


@dataclass(frozen=True, slots=True)
class PoolMetrics:
    """
    Current capacity and maintenance snapshot for one pool inside a datastore cluster.
    """

    pool_id: UUID
    node_id: UUID
    pool_name: str
    pool_type: str
    capacity_bytes: int
    available_bytes: int
    reserved_bytes: int
    maintenance_mode: bool = False
    weight: int = 100

    @property
    def free_bytes(self) -> int:
        """
        Net unreserved free bytes available on this pool.
        """
        return max(0, self.available_bytes - max(0, self.reserved_bytes))


@dataclass(frozen=True, slots=True)
class DiskPlacement:
    """
    A virtual disk considered by SDRS placement or storage rebalancing.
    """

    disk_id: UUID
    vm_id: UUID
    node_id: UUID
    pool_id: UUID
    capacity_bytes: int
    volume_name: str
    storage_policy_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AffinityRuleFact:
    """
    Storage affinity or anti-affinity rule evaluated by SDRS.
    """

    rule_type: str
    vm_ids: tuple[UUID, ...]
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class PlannedSdrsMove:
    """
    A recommended disk migration across pools in a datastore cluster.
    """

    disk_id: UUID
    vm_id: UUID
    source_pool_id: UUID
    target_pool_id: UUID
    source_util_pct: float
    target_util_pct: float
    reason: str


def pool_utilization_pct(
    capacity_bytes: int, available_bytes: int, reserved_bytes: int = DEFAULT_POOL_UTILIZATION_PCT_RESERVED_BYTES
) -> float:
    """
    Compute storage pool used percentage ``[0.0, 100.0]`` factoring active reservations.

    :param capacity_bytes: total pool capacity in bytes.
    :param available_bytes: hypervisor-reported free bytes.
    :param reserved_bytes: pending reservation bytes not yet allocated.
    :return: Storage pool used percentage ``[0.0, 100.0]`` factoring active reservations.
    """
    if capacity_bytes <= 0:
        return 100.0

    free = max(0, available_bytes - max(0, reserved_bytes))
    used = max(0, capacity_bytes - min(capacity_bytes, free))
    return round((used / capacity_bytes) * 100.0, 2)


def cluster_imbalance_pct(pools: Sequence[PoolMetrics]) -> float:
    """
    Compute the spread in utilization percentages between active member pools.

    :param pools: member pool metric snapshots.
    :return: The spread in utilization percentages between active member pools.
    """
    active = [
        pool_utilization_pct(p.capacity_bytes, p.available_bytes, p.reserved_bytes)
        for p in pools
        if not p.maintenance_mode and p.capacity_bytes > 0
    ]
    if len(active) < 2:
        return 0.0

    return round(max(active) - min(active), 2)


@dataclass(frozen=True, slots=True)
class PoolPlacementConstraints:
    """
    Node, excluded pools and policy backend-type restrictions for disk placement.
    """

    node_id: UUID | None = None
    excluded_pool_ids: frozenset[UUID] = frozenset()
    allowed_pool_types: Sequence[str] | None = None


def pick_best_pool_in_datastore_cluster(
    pools: Sequence[PoolMetrics],
    required_bytes: int,
    constraints: PoolPlacementConstraints = PoolPlacementConstraints(),
) -> PoolMetrics | None:
    """
    Select the least utilized active pool matching capacity and placement restrictions.

    :param pools: member pool metrics.
    :param required_bytes: space required for the disk.
    :param constraints: node, excluded pools and allowed backend types.
    :return: The least utilized active pool matching capacity and placement restrictions.
    """
    allowed = set(constraints.allowed_pool_types) if constraints.allowed_pool_types else None
    candidates = [
        p
        for p in pools
        if not p.maintenance_mode
        and p.pool_id not in constraints.excluded_pool_ids
        and (constraints.node_id is None or p.node_id == constraints.node_id)
        and (allowed is None or p.pool_type in allowed)
        and p.free_bytes >= required_bytes
    ]
    if not candidates:
        return None

    return min(
        candidates,
        key=lambda p: (
            pool_utilization_pct(p.capacity_bytes, p.available_bytes, p.reserved_bytes),
            -p.free_bytes,
            str(p.pool_id),
        ),
    )
