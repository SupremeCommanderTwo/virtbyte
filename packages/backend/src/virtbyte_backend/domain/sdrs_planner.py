"""
SDRS recommendation planner for maintenance evacuation, anti-affinity, and space rebalancing.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from virtbyte_backend.domain.sdrs import (
    AffinityRuleFact,
    DiskPlacement,
    PlannedSdrsMove,
    PoolMetrics,
    PoolPlacementConstraints,
    cluster_imbalance_pct,
    pick_best_pool_in_datastore_cluster,
    pool_utilization_pct,
)

__all__ = ["SdrsOptions", "recommend_sdrs_moves"]


@dataclass(frozen=True, slots=True)
class SdrsOptions:
    """
    Placement restrictions and thresholds for one planning cycle.
    """

    utilization_threshold_pct: int = 80
    max_imbalance_pct: int = 15
    allowed_pool_types_by_policy: dict[UUID, list[str]] | None = None
    max_recommendations: int = 16


def recommend_sdrs_moves(
    pools: Sequence[PoolMetrics],
    disks: Sequence[DiskPlacement],
    rules: Sequence[AffinityRuleFact],
    options: SdrsOptions = SdrsOptions(),
) -> list[PlannedSdrsMove]:
    """
    Generate SDRS move recommendations for maintenance, anti-affinity, and space balance.

    :param pools: current pool metrics inside the datastore cluster.
    :param disks: managed disks currently residing in those pools.
    :param rules: enabled storage affinity and anti-affinity rules.
    :param options: placement restrictions and balancing thresholds.
    """
    planner = _SdrsPlanner(pools, disks, options)
    planner.evacuate_maintenance()
    planner.enforce_anti_affinity(rules)
    planner.balance()
    return planner.moves


class _SdrsPlanner:
    """
    Simulate disk moves and maintain capacity and placement state during a planning cycle.
    """

    def __init__(self, pools: Sequence[PoolMetrics], disks: Sequence[DiskPlacement], options: SdrsOptions) -> None:
        """
        Initialize the planner from current pool and disk facts.

        :param pools: current pool metrics.
        :param disks: current disk placements.
        :param options: planning thresholds and policy pool allowlists.
        """
        self._pools = {pool.pool_id: pool for pool in pools}
        self._disks = disks
        self._disk_pool = {disk.disk_id: disk.pool_id for disk in disks}
        self._options = options

        self.moves: list[PlannedSdrsMove] = []
        self._moved: set[UUID] = set()

    def evacuate_maintenance(self) -> None:
        """
        Evacuate disks from pools in maintenance mode.
        """
        for disk in self._disks:
            if len(self.moves) >= self._options.max_recommendations:
                return

            source_id = self._disk_pool[disk.disk_id]
            source = self._pools.get(source_id)
            if source is None or not source.maintenance_mode:
                continue

            target = self._pick_target(disk, frozenset({source_id}))
            if target is not None:
                self._record(disk, source_id, target.pool_id, "Datastore maintenance evacuation")

    def enforce_anti_affinity(self, rules: Sequence[AffinityRuleFact]) -> None:
        """
        Resolve storage anti-affinity collisions across VMs or disks sharing a pool.

        :param rules: affinity and anti-affinity rules in planning order.
        """
        disks_by_vm: dict[UUID, list[DiskPlacement]] = defaultdict(list)
        for disk in self._disks:
            disks_by_vm[disk.vm_id].append(disk)

        for rule in rules:
            if not rule.enabled or len(self.moves) >= self._options.max_recommendations:
                continue

            if rule.rule_type == "vmdk_anti_affinity":
                for vm_id in rule.vm_ids:
                    self._separate_group(disks_by_vm.get(vm_id, []))
            elif rule.rule_type == "vm_anti_affinity":
                members = set(rule.vm_ids)
                self._separate_vm_disks([disk for disk in self._disks if disk.vm_id in members])

    def balance(self) -> None:
        """
        Generate capacity relief and spread-balancing moves across active pools.
        """
        for _ in range(self._options.max_recommendations - len(self.moves)):
            active = [pool for pool in self._pools.values() if not pool.maintenance_mode and pool.capacity_bytes > 0]
            if len(active) < 2:
                return

            busiest = max(active, key=_utilization)
            busy_util = _utilization(busiest)
            reason = self._balance_reason(busy_util, cluster_imbalance_pct(active))
            if reason is None:
                return

            move = self._pick_balance_move(active, busiest, busy_util)
            if move is None:
                return

            disk, target = move
            self._record(disk, busiest.pool_id, target.pool_id, reason)

    def _separate_group(self, disks: list[DiskPlacement]) -> None:
        """
        Place disks of one VM onto distinct pools where possible.

        :param disks: disk group covered by a VMDK anti-affinity rule.
        """
        seen: set[UUID] = set()
        for disk in disks:
            pool_id = self._disk_pool[disk.disk_id]
            if pool_id not in seen:
                seen.add(pool_id)
                continue

            if disk.disk_id in self._moved:
                continue

            target = self._pick_target(disk, frozenset(seen))
            if target is not None:
                self._record(disk, pool_id, target.pool_id, "VMDK anti-affinity")
                seen.add(target.pool_id)

    def _separate_vm_disks(self, disks: list[DiskPlacement]) -> None:
        """
        Separate disks belonging to different VMs covered by an anti-affinity rule.

        :param disks: disk group belonging to the rule member VMs.
        """
        vm_pools: dict[UUID, UUID] = {}
        used: set[UUID] = set()
        for disk in disks:
            pool_id = self._disk_pool[disk.disk_id]
            owner_pool = vm_pools.get(disk.vm_id)
            if owner_pool is None and pool_id not in used:
                vm_pools[disk.vm_id] = pool_id
                used.add(pool_id)
                continue

            if owner_pool == pool_id or disk.disk_id in self._moved:
                continue

            target = self._pick_target(disk, frozenset(used))
            if target is not None:
                self._record(disk, pool_id, target.pool_id, "VM storage anti-affinity")
                vm_pools[disk.vm_id] = target.pool_id
                used.add(target.pool_id)

    def _balance_reason(self, busiest: float, imbalance: float) -> str | None:
        """
        Return the applicable balancing reason when a threshold is exceeded.

        :param busiest: utilization percentage of the busiest active pool.
        :param imbalance: utilization spread across active pools.
        :return: The applicable balancing reason when a threshold is exceeded.
        """
        threshold = self._options.utilization_threshold_pct
        max_spread = self._options.max_imbalance_pct
        if busiest >= threshold:
            return f"Pool utilization {busiest:.1f}% >= {threshold}% threshold"

        if imbalance > max_spread:
            return f"Space imbalance {imbalance:.1f}% > {max_spread}% max spread"

        return None

    def _pick_balance_move(
        self, active: list[PoolMetrics], busiest: PoolMetrics, busy_util: float
    ) -> tuple[DiskPlacement, PoolMetrics] | None:
        """
        Choose the first eligible move that provides sufficient space-utilization relief.

        :param active: active storage pools.
        :param busiest: the pool requiring balancing relief.
        :param busy_util: its utilization percentage.
        """
        candidates = [
            disk
            for disk in self._disks
            if self._disk_pool[disk.disk_id] == busiest.pool_id and disk.disk_id not in self._moved
        ]
        for disk in candidates:
            target = self._pick_target(disk, frozenset({busiest.pool_id}), active)
            if target is not None and busy_util - _utilization(target) >= 5.0:
                return disk, target

        return None

    def _pick_target(
        self, disk: DiskPlacement, excluded: frozenset[UUID], pools: Sequence[PoolMetrics] | None = None
    ) -> PoolMetrics | None:
        """
        Select a permitted target pool for a candidate disk.

        :param disk: disk proposed for relocation.
        :param excluded: pools that would violate the current rule.
        :param pools: optional subset of eligible pools.
        :return: A permitted target pool for a candidate disk.
        """
        policy_types = self._options.allowed_pool_types_by_policy or {}
        allowed = policy_types.get(disk.storage_policy_id) if disk.storage_policy_id else None
        return pick_best_pool_in_datastore_cluster(
            list(self._pools.values()) if pools is None else pools,
            disk.capacity_bytes,
            PoolPlacementConstraints(node_id=disk.node_id, excluded_pool_ids=excluded, allowed_pool_types=allowed),
        )

    def _record(self, disk: DiskPlacement, src: UUID, dst: UUID, reason: str) -> None:
        """
        Record one simulated move and update both pools' available space.

        :param disk: disk being moved.
        :param src: source pool UUID.
        :param dst: target pool UUID.
        :param reason: recommendation reason.
        """
        source, target = self._pools[src], self._pools[dst]
        self.moves.append(
            PlannedSdrsMove(disk.disk_id, disk.vm_id, src, dst, _utilization(source), _utilization(target), reason)
        )

        self._moved.add(disk.disk_id)
        self._disk_pool[disk.disk_id] = dst
        self._pools[src] = _adjust_pool_free(source, disk.capacity_bytes)
        self._pools[dst] = _adjust_pool_free(target, -disk.capacity_bytes)


def _utilization(pool: PoolMetrics) -> float:
    """
    Compute utilization from a simulated pool snapshot.

    :param pool: current pool metrics.
    :return: Utilization from a simulated pool snapshot.
    """
    return pool_utilization_pct(pool.capacity_bytes, pool.available_bytes, pool.reserved_bytes)


def _adjust_pool_free(pool: PoolMetrics, delta_bytes: int) -> PoolMetrics:
    """
    Copy a pool snapshot with its simulated available space adjusted.

    :param pool: current metrics snapshot.
    :param delta_bytes: positive when freeing space or negative when consuming space.
    """
    next_avail = max(0, min(pool.capacity_bytes, pool.available_bytes + delta_bytes))
    return replace(pool, available_bytes=next_avail)
