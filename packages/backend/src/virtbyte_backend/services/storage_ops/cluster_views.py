"""
View assembly and pool metric helpers for Datastore Clusters and SDRS recommendations.
"""

from uuid import UUID

from virtbyte_backend.domain.sdrs import PoolMetrics, cluster_imbalance_pct, pool_utilization_pct
from virtbyte_backend.models import (
    DatastoreCluster,
    DatastoreClusterMember,
    SdrsRecommendation,
    StorageAffinityRule,
    StoragePool,
)
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_clusters import StorageClusterRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.storage_clusters import (
    DatastoreClusterView,
    DatastoreMemberPoolView,
    SdrsRecommendationView,
    StorageAffinityRuleView,
    recommendation_to_view,
)

__all__ = ["load_pool_metrics", "render_cluster_view", "render_recommendations", "rule_to_view"]


async def load_pool_metrics(
    dc_id: UUID, repo: StorageClusterRepository, storage: StorageRepository
) -> list[PoolMetrics]:
    """
    Load live capacity and reservation metrics for all member pools in ``dc_id``.

    :param dc_id: datastore cluster UUID.
    :param repo: storage cluster repository.
    :param storage: base storage reservation repository.
    :return: Live capacity and reservation metrics for all member pools in ``dc_id``.
    """
    members = await repo.list_members(dc_id)
    pools = await repo.get_pools_map([m.pool_id for m in members])
    metrics: list[PoolMetrics] = []
    for m in members:
        pool = pools.get(m.pool_id)
        if pool is None:
            continue

        reserved = await storage.reserved_bytes(pool.id)
        metrics.append(_pool_metrics(m, pool, reserved))

    return metrics


async def render_cluster_view(
    cluster: DatastoreCluster, repo: StorageClusterRepository, storage: StorageRepository
) -> DatastoreClusterView:
    """
    Assemble full API view for ``cluster`` including member utilization and affinity rules.

    :param cluster: datastore cluster ORM row.
    :param repo: storage cluster repository.
    :param storage: base storage reservation repository.
    """
    members = await repo.list_members(cluster.id)
    pools = await repo.get_pools_map([m.pool_id for m in members])
    rules = await repo.list_rules(cluster.id)
    pending = await repo.list_recommendations(cluster.id, status="PENDING")

    member_views: list[DatastoreMemberPoolView] = []
    metrics: list[PoolMetrics] = []
    total_cap = 0
    total_avail = 0
    for m in members:
        pool = pools.get(m.pool_id)
        if pool is None:
            continue

        reserved = await storage.reserved_bytes(pool.id)
        util = pool_utilization_pct(pool.capacity_bytes, pool.available_bytes, reserved)
        total_cap += pool.capacity_bytes
        total_avail += max(0, pool.available_bytes - reserved)

        metrics.append(_pool_metrics(m, pool, reserved))
        member_views.append(_member_view(m, pool, util))

    return DatastoreClusterView(
        id=cluster.id,
        cluster_id=cluster.cluster_id,
        name=cluster.name,
        description=cluster.description,
        sdrs_enabled=cluster.sdrs_enabled,
        sdrs_mode=cluster.sdrs_mode,
        space_utilization_threshold_pct=cluster.space_utilization_threshold_pct,
        max_imbalance_pct=cluster.max_imbalance_pct,
        default_policy_id=cluster.default_policy_id,
        total_capacity_bytes=total_cap,
        total_available_bytes=total_avail,
        utilization_pct=pool_utilization_pct(total_cap, total_avail) if total_cap > 0 else 0.0,
        imbalance_pct=cluster_imbalance_pct(metrics),
        members=member_views,
        affinity_rules=[rule_to_view(r) for r in rules],
        pending_recommendations=len(pending),
        created_at_unix_ms=unix_ms(cluster.created_at),
    )


async def render_recommendations(
    rows: list[SdrsRecommendation],
    repo: StorageClusterRepository,
    ops: StorageOpsRepository,
    vms: ManagedVmRepository,
) -> list[SdrsRecommendationView]:
    """
    Resolve human-readable VM, disk, and pool names for SDRS recommendation rows.

    :param rows: list of SDRS recommendation ORM records.
    :param repo: storage cluster repository.
    :param ops: storage ops repository.
    :param vms: VM repository.
    :return: Human-readable VM, disk, and pool names for SDRS recommendation rows.
    """
    pool_ids = list({r.source_pool_id for r in rows} | {r.target_pool_id for r in rows})
    pools = await repo.get_pools_map(pool_ids)
    views: list[SdrsRecommendationView] = []
    for rec in rows:
        disk = await ops.get_disk_by_id(rec.disk_id)
        vm = await vms.get(rec.vm_id)
        views.append(recommendation_to_view(rec, disk, vm, pools))

    return views


def rule_to_view(rule: StorageAffinityRule) -> StorageAffinityRuleView:
    """
    Convert a ``StorageAffinityRule`` ORM row into an API view.

    :param rule: ORM row.
    """
    return StorageAffinityRuleView(
        id=rule.id,
        datastore_cluster_id=rule.datastore_cluster_id,
        name=rule.name,
        rule_type=rule.rule_type,
        vm_ids=[UUID(v) for v in (rule.vm_ids or [])],
        enabled=rule.enabled,
        created_at_unix_ms=unix_ms(rule.created_at),
    )


def _pool_metrics(member: DatastoreClusterMember, pool: StoragePool, reserved: int) -> PoolMetrics:
    """
    Build capacity metrics for a datastore cluster member.

    :param member: cluster membership row.
    :param pool: backing pool inventory.
    :param reserved: bytes reserved by the platform.
    :return: Capacity metrics for a datastore cluster member.
    """
    return PoolMetrics(
        pool_id=pool.id,
        node_id=pool.node_id,
        pool_name=pool.name,
        pool_type=pool.type,
        capacity_bytes=pool.capacity_bytes,
        available_bytes=pool.available_bytes,
        reserved_bytes=reserved,
        maintenance_mode=member.maintenance_mode,
        weight=member.weight,
    )


def _member_view(member: DatastoreClusterMember, pool: StoragePool, utilization: float) -> DatastoreMemberPoolView:
    """
    Render the member's live capacity and maintenance state.

    :param member: cluster membership row.
    :param pool: backing pool inventory.
    :param utilization: calculated utilization percentage.
    """
    return DatastoreMemberPoolView(
        id=member.id,
        pool_id=pool.id,
        node_id=pool.node_id,
        pool_name=pool.name,
        pool_type=pool.type,
        capacity_bytes=pool.capacity_bytes,
        available_bytes=pool.available_bytes,
        utilization_pct=utilization,
        maintenance_mode=member.maintenance_mode,
        weight=member.weight,
    )
