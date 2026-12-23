"""
Database repository for datastore clusters, members, affinity rules, SDRS recommendations, and disk compliance.
"""

from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    DatastoreCluster,
    DatastoreClusterMember,
    ManagedVm,
    SdrsRecommendation,
    StorageAffinityRule,
    StoragePolicy,
    StoragePool,
    VirtualDisk,
)

__all__ = ["StorageClusterRepository"]


class StorageClusterRepository:
    """
    Queries and persistence helpers for datastore clusters, SDRS, and policy compliance.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request-scoped SQLAlchemy async session.
        """
        self._session = session

    async def list_clusters(self) -> list[DatastoreCluster]:
        """
        Return all datastore clusters ordered by creation time.

        :return: All datastore clusters ordered by creation time.
        """
        stmt = select(DatastoreCluster).order_by(DatastoreCluster.created_at, DatastoreCluster.id)
        return list(await self._session.scalars(stmt))

    async def get_cluster(self, dc_id: UUID) -> DatastoreCluster | None:
        """
        Fetch one datastore cluster by primary key.

        :param dc_id: datastore cluster UUID.
        :return: One datastore cluster by primary key.
        """
        return await self._session.get(DatastoreCluster, dc_id)

    async def name_taken(self, name: str) -> bool:
        """
        Check whether a datastore cluster name already exists (case-insensitive).

        :param name: candidate name.
        """
        stmt = select(DatastoreCluster.id).where(func.lower(DatastoreCluster.name) == name.lower())
        return await self._session.scalar(stmt) is not None

    async def add_cluster(self, cluster: DatastoreCluster) -> None:
        """
        Persist a newly created datastore cluster.

        :param cluster: ORM row.
        """
        self._session.add(cluster)
        await self._session.flush()

    async def delete_cluster(self, cluster: DatastoreCluster) -> None:
        """
        Remove a datastore cluster and cascade-delete members, rules, and recommendations.

        :param cluster: ORM row.
        """
        await self._session.delete(cluster)

    async def list_members(self, dc_id: UUID | None = None) -> list[DatastoreClusterMember]:
        """
        List datastore cluster pool memberships, optionally scoped to ``dc_id``.

        :param dc_id: optional datastore cluster UUID filter.
        :return: The list of datastore cluster pool memberships, optionally scoped to ``dc_id``.
        """
        stmt = select(DatastoreClusterMember).order_by(DatastoreClusterMember.created_at, DatastoreClusterMember.id)
        if dc_id is not None:
            stmt = stmt.where(DatastoreClusterMember.datastore_cluster_id == dc_id)

        return list(await self._session.scalars(stmt))

    async def get_member(self, dc_id: UUID, pool_id: UUID) -> DatastoreClusterMember | None:
        """
        Fetch one member record by ``(datastore_cluster_id, pool_id)``.

        :param dc_id: datastore cluster UUID.
        :param pool_id: observed ``StoragePool`` UUID.
        :return: One member record by ``(datastore_cluster_id, pool_id)``.
        """
        stmt = select(DatastoreClusterMember).where(
            DatastoreClusterMember.datastore_cluster_id == dc_id,
            DatastoreClusterMember.pool_id == pool_id,
        )
        return await self._session.scalar(stmt)

    async def add_member(self, member: DatastoreClusterMember) -> None:
        """
        Attach a storage pool to a datastore cluster.

        :param member: ORM row.
        """
        self._session.add(member)
        await self._session.flush()

    async def delete_member(self, member: DatastoreClusterMember) -> None:
        """
        Detach a storage pool from a datastore cluster.

        :param member: ORM row.
        """
        await self._session.delete(member)

    async def list_rules(self, dc_id: UUID) -> list[StorageAffinityRule]:
        """
        List storage affinity/anti-affinity rules for ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :return: The list of storage affinity/anti-affinity rules for ``dc_id``.
        """
        stmt = (
            select(StorageAffinityRule)
            .where(StorageAffinityRule.datastore_cluster_id == dc_id)
            .order_by(StorageAffinityRule.created_at, StorageAffinityRule.id)
        )
        return list(await self._session.scalars(stmt))

    async def get_rule(self, dc_id: UUID, rule_id: UUID) -> StorageAffinityRule | None:
        """
        Fetch one storage affinity rule inside ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param rule_id: affinity rule UUID.
        :return: One storage affinity rule inside ``dc_id``.
        """
        stmt = select(StorageAffinityRule).where(
            StorageAffinityRule.datastore_cluster_id == dc_id,
            StorageAffinityRule.id == rule_id,
        )
        return await self._session.scalar(stmt)

    async def rule_name_taken(self, dc_id: UUID, name: str) -> bool:
        """
        Check whether ``name`` is already defined in ``dc_id`` (case-insensitive).

        :param dc_id: datastore cluster UUID.
        :param name: rule name.
        """
        stmt = select(StorageAffinityRule.id).where(
            StorageAffinityRule.datastore_cluster_id == dc_id,
            func.lower(StorageAffinityRule.name) == name.lower(),
        )
        return await self._session.scalar(stmt) is not None

    async def add_rule(self, rule: StorageAffinityRule) -> None:
        """
        Persist a new storage affinity rule.

        :param rule: ORM row.
        """
        self._session.add(rule)
        await self._session.flush()

    async def delete_rule(self, rule: StorageAffinityRule) -> None:
        """
        Delete a storage affinity rule.

        :param rule: ORM row.
        """
        await self._session.delete(rule)

    async def list_recommendations(self, dc_id: UUID, *, status: str | None = None) -> list[SdrsRecommendation]:
        """
        List SDRS recommendations for ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param status: optional ``PENDING`` / ``APPLIED`` / ``DISMISSED`` filter.
        :return: The list of sDRS recommendations for ``dc_id``.
        """
        stmt = (
            select(SdrsRecommendation)
            .where(SdrsRecommendation.datastore_cluster_id == dc_id)
            .order_by(SdrsRecommendation.created_at.desc(), SdrsRecommendation.id)
        )
        if status is not None:
            stmt = stmt.where(SdrsRecommendation.status == status)

        return list(await self._session.scalars(stmt))

    async def get_recommendation(self, dc_id: UUID, rec_id: UUID) -> SdrsRecommendation | None:
        """
        Fetch one SDRS recommendation inside ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param rec_id: recommendation UUID.
        :return: One SDRS recommendation inside ``dc_id``.
        """
        stmt = select(SdrsRecommendation).where(
            SdrsRecommendation.datastore_cluster_id == dc_id,
            SdrsRecommendation.id == rec_id,
        )
        return await self._session.scalar(stmt)

    async def clear_pending_recommendations(self, dc_id: UUID) -> None:
        """
        Remove prior ``PENDING`` recommendations before recording a fresh evaluation pass.

        :param dc_id: datastore cluster UUID.
        """
        await self._session.execute(
            delete(SdrsRecommendation).where(
                SdrsRecommendation.datastore_cluster_id == dc_id,
                SdrsRecommendation.status == "PENDING",
            )
        )

    async def add_recommendations(self, items: list[SdrsRecommendation]) -> None:
        """
        Persist generated SDRS recommendations.

        :param items: list of ORM rows.
        """
        self._session.add_all(items)
        await self._session.flush()

    async def get_pools_map(self, pool_ids: list[UUID]) -> dict[UUID, StoragePool]:
        """
        Fetch observed ``StoragePool`` rows indexed by ID.

        :param pool_ids: pool UUIDs to look up.
        :return: Observed ``StoragePool`` rows indexed by ID.
        """
        if not pool_ids:
            return {}

        rows = await self._session.scalars(select(StoragePool).where(StoragePool.id.in_(pool_ids)))
        return {row.id: row for row in rows}

    async def get_pool(self, pool_id: UUID) -> StoragePool | None:
        """
        Fetch one observed ``StoragePool`` row.

        :param pool_id: pool UUID.
        :return: One observed ``StoragePool`` row.
        """
        return await self._session.get(StoragePool, pool_id)

    async def list_ready_disks_in_pools(self, pool_ids: list[UUID]) -> list[tuple[VirtualDisk, ManagedVm]]:
        """
        Return ``(VirtualDisk, ManagedVm)`` pairs for READY root/data disks residing in ``pool_ids``.

        :param pool_ids: pool UUIDs in a datastore cluster.
        :return: ``(VirtualDisk, ManagedVm)`` pairs for READY root/data disks residing in ``pool_ids``.
        """
        if not pool_ids:
            return []

        stmt = (
            select(VirtualDisk, ManagedVm)
            .join(ManagedVm, VirtualDisk.vm_id == ManagedVm.id)
            .where(
                VirtualDisk.pool_id.in_(pool_ids),
                VirtualDisk.state == "READY",
                VirtualDisk.role.in_(("root", "data")),
            )
            .order_by(VirtualDisk.capacity_bytes.desc(), VirtualDisk.id)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(disk, vm) for disk, vm in rows]

    async def list_disks_with_policies(
        self, *, project_id: UUID | None = None
    ) -> list[tuple[VirtualDisk, ManagedVm, StoragePool, StoragePolicy | None]]:
        """
        Fetch READY disks joined with VM, pool, and optional explicit/VM-level storage policy.

        :param project_id: optional project filter.
        :return: READY disks joined with VM, pool, and optional explicit/VM-level storage policy.
        """
        stmt = (
            select(VirtualDisk, ManagedVm, StoragePool, StoragePolicy)
            .join(ManagedVm, VirtualDisk.vm_id == ManagedVm.id)
            .join(StoragePool, VirtualDisk.pool_id == StoragePool.id)
            .outerjoin(
                StoragePolicy,
                func.coalesce(VirtualDisk.storage_policy_id, ManagedVm.storage_policy_id) == StoragePolicy.id,
            )
            .where(VirtualDisk.state == "READY", VirtualDisk.role.in_(("root", "data")))
            .order_by(VirtualDisk.created_at.desc(), VirtualDisk.id)
        )
        if project_id is not None:
            stmt = stmt.where(VirtualDisk.project_id == project_id)

        rows = (await self._session.execute(stmt)).all()
        return [(disk, vm, pool, policy) for disk, vm, pool, policy in rows]

    async def list_all_policies(self) -> list[StoragePolicy]:
        """
        Fetch all storage policies indexed by caller.

        :return: All storage policies indexed by caller.
        """
        return list(await self._session.scalars(select(StoragePolicy).order_by(StoragePolicy.name)))
