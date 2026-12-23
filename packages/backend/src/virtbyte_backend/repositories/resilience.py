"""
Database repositories for Live Migration (Slice 29), Cluster HA & DRS (Slice 30) and Fault Tolerance (Slice 31).
"""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    AffinityRule,
    ClusterResiliencePolicy,
    DrsRecommendation,
    FaultTolerancePair,
    HaFailoverEvent,
    ManagedVm,
    MigrationOperation,
    Node,
    ResourcePool,
    StoragePool,
    VirtualDisk,
)

__all__ = ["ResilienceRepository"]


class ResilienceRepository:
    """
    Persistence access for live migrations, cluster HA/DRS policies and fault tolerance pairs.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the repository to a request database session.

        :param session: active async SQLAlchemy session.
        """
        self._session = session

    async def get_migration_by_task(self, task_id: UUID) -> MigrationOperation | None:
        """
        Look up a migration record associated with an operation task.

        :param task_id: operation task UUID.
        """
        result = await self._session.execute(select(MigrationOperation).where(MigrationOperation.task_id == task_id))
        return result.scalar_one_or_none()

    async def list_migrations_for_vm(self, project_id: UUID, vm_id: UUID) -> list[MigrationOperation]:
        """
        List recent migrations recorded for a managed VM.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :return: The list of recent migrations recorded for a managed VM.
        """
        result = await self._session.execute(
            select(MigrationOperation)
            .where(MigrationOperation.project_id == project_id, MigrationOperation.vm_id == vm_id)
            .order_by(MigrationOperation.created_at.desc())
        )
        return list(result.scalars())

    def add_migration(self, op: MigrationOperation) -> MigrationOperation:
        """
        Stage a new migration record for commit.

        :param op: migration ORM instance.
        """
        self._session.add(op)
        return op

    async def get_policy(self, cluster_id: UUID) -> ClusterResiliencePolicy | None:
        """
        Fetch the cluster HA/DRS configuration row if created.

        :param cluster_id: cluster UUID.
        :return: The cluster HA/DRS configuration row if created.
        """
        result = await self._session.execute(
            select(ClusterResiliencePolicy).where(ClusterResiliencePolicy.cluster_id == cluster_id)
        )
        return result.scalar_one_or_none()

    def add_policy(self, policy: ClusterResiliencePolicy) -> ClusterResiliencePolicy:
        """
        Persist a new cluster resilience policy row.

        :param policy: policy ORM instance.
        """
        self._session.add(policy)
        return policy

    async def list_resource_pools(self, cluster_id: UUID) -> list[ResourcePool]:
        """
        List resource pools configured within a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of resource pools configured within a cluster.
        """
        result = await self._session.execute(
            select(ResourcePool).where(ResourcePool.cluster_id == cluster_id).order_by(ResourcePool.name)
        )
        return list(result.scalars())

    async def get_resource_pool(self, cluster_id: UUID, pool_id: UUID) -> ResourcePool | None:
        """
        Fetch one resource pool in a cluster.

        :param cluster_id: cluster UUID.
        :param pool_id: resource pool UUID.
        :return: One resource pool in a cluster.
        """
        result = await self._session.execute(
            select(ResourcePool).where(ResourcePool.cluster_id == cluster_id, ResourcePool.id == pool_id)
        )
        return result.scalar_one_or_none()

    def add_resource_pool(self, pool: ResourcePool) -> ResourcePool:
        """
        Persist a cluster resource pool row.

        :param pool: resource pool ORM instance.
        """
        self._session.add(pool)
        return pool

    async def delete_resource_pool(self, pool: ResourcePool) -> None:
        """
        Remove a cluster resource pool row.

        :param pool: resource pool ORM instance.
        """
        await self._session.delete(pool)

    async def list_affinity_rules(self, cluster_id: UUID) -> list[AffinityRule]:
        """
        List VM/host affinity rules configured for a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of vM/host affinity rules configured for a cluster.
        """
        result = await self._session.execute(
            select(AffinityRule).where(AffinityRule.cluster_id == cluster_id).order_by(AffinityRule.name)
        )
        return list(result.scalars())

    async def get_affinity_rule(self, cluster_id: UUID, rule_id: UUID) -> AffinityRule | None:
        """
        Fetch one affinity rule inside a cluster.

        :param cluster_id: cluster UUID.
        :param rule_id: rule UUID.
        :return: One affinity rule inside a cluster.
        """
        result = await self._session.execute(
            select(AffinityRule).where(AffinityRule.cluster_id == cluster_id, AffinityRule.id == rule_id)
        )
        return result.scalar_one_or_none()

    def add_affinity_rule(self, rule: AffinityRule) -> AffinityRule:
        """
        Persist a new cluster affinity rule.

        :param rule: affinity rule ORM instance.
        """
        self._session.add(rule)
        return rule

    async def delete_affinity_rule(self, rule: AffinityRule) -> None:
        """
        Delete an affinity rule row.

        :param rule: affinity rule ORM instance.
        """
        await self._session.delete(rule)

    async def list_ha_events(self, cluster_id: UUID) -> list[HaFailoverEvent]:
        """
        List HA failover events for a cluster ordered newest first.

        :param cluster_id: cluster UUID.
        :return: The list of hA failover events for a cluster ordered newest first.
        """
        result = await self._session.execute(
            select(HaFailoverEvent)
            .where(HaFailoverEvent.cluster_id == cluster_id)
            .order_by(HaFailoverEvent.created_at.desc())
            .limit(50)
        )
        return list(result.scalars())

    def add_ha_event(self, event: HaFailoverEvent) -> HaFailoverEvent:
        """
        Persist an HA failover event record.

        :param event: HA event ORM instance.
        """
        self._session.add(event)
        return event

    async def list_drs_recommendations(self, cluster_id: UUID) -> list[DrsRecommendation]:
        """
        List DRS recommendations for a cluster ordered newest first.

        :param cluster_id: cluster UUID.
        :return: The list of dRS recommendations for a cluster ordered newest first.
        """
        result = await self._session.execute(
            select(DrsRecommendation)
            .where(DrsRecommendation.cluster_id == cluster_id)
            .order_by(DrsRecommendation.created_at.desc())
            .limit(50)
        )
        return list(result.scalars())

    async def get_drs_recommendation(self, cluster_id: UUID, rec_id: UUID) -> DrsRecommendation | None:
        """
        Fetch one DRS recommendation inside a cluster.

        :param cluster_id: cluster UUID.
        :param rec_id: recommendation UUID.
        :return: One DRS recommendation inside a cluster.
        """
        result = await self._session.execute(
            select(DrsRecommendation).where(DrsRecommendation.cluster_id == cluster_id, DrsRecommendation.id == rec_id)
        )
        return result.scalar_one_or_none()

    def add_drs_recommendation(self, rec: DrsRecommendation) -> DrsRecommendation:
        """
        Persist a DRS recommendation row.

        :param rec: recommendation ORM instance.
        """
        self._session.add(rec)
        return rec

    async def clear_proposed_drs_recommendations(self, cluster_id: UUID) -> None:
        """
        Remove prior unapplied ``proposed`` DRS recommendations before storing a fresh evaluation pass.

        :param cluster_id: cluster UUID.
        """
        await self._session.execute(
            delete(DrsRecommendation).where(
                DrsRecommendation.cluster_id == cluster_id,
                DrsRecommendation.status == "proposed",
            )
        )

    async def get_ft_pair_for_vm(self, vm_id: UUID) -> FaultTolerancePair | None:
        """
        Fetch active or configured Fault Tolerance pair for one VM.

        :param vm_id: managed VM UUID.
        :return: Active or configured Fault Tolerance pair for one VM.
        """
        result = await self._session.execute(select(FaultTolerancePair).where(FaultTolerancePair.vm_id == vm_id))
        return result.scalar_one_or_none()

    def add_ft_pair(self, pair: FaultTolerancePair) -> FaultTolerancePair:
        """
        Persist a new Fault Tolerance pair row.

        :param pair: FT pair ORM instance.
        """
        self._session.add(pair)
        return pair

    async def cluster_nodes(self, cluster_id: UUID) -> list[Node]:
        """
        List all non-revoked nodes in a cluster.

        :param cluster_id: cluster UUID.
        :return: All non-revoked nodes in a cluster.
        """
        result = await self._session.execute(
            select(Node).where(Node.cluster_id == cluster_id, Node.revoked.is_(False)).order_by(Node.name)
        )
        return list(result.scalars())

    async def cluster_vms(self, node_ids: list[UUID]) -> list[ManagedVm]:
        """
        List active (non-deleted) managed VMs currently placed on ``node_ids``.

        :param node_ids: cluster node UUID list.
        :return: The list of active (non-deleted) managed VMs currently placed on ``node_ids``.
        """
        if not node_ids:
            return []

        result = await self._session.execute(
            select(ManagedVm).where(ManagedVm.node_id.in_(node_ids), ManagedVm.deleted_at.is_(None))
        )
        return list(result.scalars())

    async def vm_disk_pool_uuids(self, vm_id: UUID, target_node_id: UUID) -> tuple[list[UUID], bool]:
        """
        Inspect a VM's active disk storage pools and report matching libvirt pool UUIDs on target.

        :param vm_id: VM UUID.
        :param target_node_id: destination node UUID.
        :return: required pool UUID list and whether all non-detached disks share pools present on target.
        """
        disks_result = await self._session.execute(
            select(VirtualDisk).where(VirtualDisk.vm_id == vm_id, VirtualDisk.state != "DELETED")
        )
        disks = list(disks_result.scalars())
        if not disks:
            return ([], True)

        source_pool_ids = {disk.pool_id for disk in disks}
        source_pools = list(
            (await self._session.execute(select(StoragePool).where(StoragePool.id.in_(source_pool_ids)))).scalars()
        )
        target_pools = list(
            (await self._session.execute(select(StoragePool).where(StoragePool.node_id == target_node_id))).scalars()
        )

        target_uuids = {pool.pool_uuid for pool in target_pools}
        target_names = {pool.name for pool in target_pools}
        target_shared = {pool.shared_key for pool in target_pools if pool.shared_key is not None}

        required_uuids = [pool.pool_uuid for pool in source_pools]
        all_shared = all(
            pool.pool_uuid in target_uuids
            or pool.name in target_names
            or (pool.shared_key is not None and pool.shared_key in target_shared)
            for pool in source_pools
        )
        return (required_uuids, all_shared)
