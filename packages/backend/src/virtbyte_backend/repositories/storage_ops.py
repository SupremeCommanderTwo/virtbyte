"""
Database repository for Slice 21 managed storage pools, policies and OVA exports.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    ManagedStoragePool,
    Node,
    OvaExport,
    PlatformSetting,
    StoragePolicy,
    StoragePool,
    VirtualDisk,
)
from virtbyte_contracts.storage import HostPoolResult

__all__ = ["StorageOpsRepository"]


class StorageOpsRepository:
    """
    Queries and writes for managed host pools, storage policies, ISO images and OVA exports.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request-scoped SQLAlchemy async session.
        """
        self._session = session

    async def list_managed_pools(self, node_id: UUID | None = None) -> list[ManagedStoragePool]:
        """
        List managed host storage pool definitions, optionally filtered by ``node_id``.

        :param node_id: optional host node filter.
        :return: The list of managed host storage pool definitions, optionally filtered by ``node_id``.
        """
        stmt = select(ManagedStoragePool).order_by(ManagedStoragePool.created_at, ManagedStoragePool.id)
        if node_id is not None:
            stmt = stmt.where(ManagedStoragePool.node_id == node_id)

        return list(await self._session.scalars(stmt))

    async def get_managed_pool(self, node_id: UUID, pool_uuid: UUID) -> ManagedStoragePool | None:
        """
        Look up a managed storage pool on ``node_id`` by libvirt pool UUID.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        stmt = select(ManagedStoragePool).where(
            ManagedStoragePool.node_id == node_id,
            ManagedStoragePool.libvirt_uuid == pool_uuid,
        )
        return await self._session.scalar(stmt)

    async def add_managed_pool(self, pool: ManagedStoragePool) -> None:
        """
        Persist a newly created or reconciled managed storage pool record.

        :param pool: ORM row.
        """
        self._session.add(pool)
        await self._session.flush()

    async def delete_managed_pool(self, pool: ManagedStoragePool) -> None:
        """
        Delete a managed storage pool record.

        :param pool: ORM row.
        """
        await self._session.delete(pool)

    async def list_cluster_nodes(self, cluster_id: UUID) -> list[Node]:
        """
        Return all non-revoked nodes belonging to ``cluster_id`` ordered by name.

        :param cluster_id: cluster UUID.
        :return: All non-revoked nodes belonging to ``cluster_id`` ordered by name.
        """
        stmt = select(Node).where(Node.cluster_id == cluster_id, Node.revoked.is_(False)).order_by(Node.name, Node.id)
        return list(await self._session.scalars(stmt))

    async def list_cluster_shared_pools(self, cluster_id: UUID) -> list[ManagedStoragePool]:
        """
        List managed cluster-shared storage pool rows belonging to ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of managed cluster-shared storage pool rows belonging to ``cluster_id``.
        """
        stmt = (
            select(ManagedStoragePool)
            .where(ManagedStoragePool.cluster_id == cluster_id, ManagedStoragePool.shared_key.is_not(None))
            .order_by(ManagedStoragePool.created_at, ManagedStoragePool.id)
        )
        return list(await self._session.scalars(stmt))

    async def list_managed_by_shared_key(self, cluster_id: UUID, shared_key: str) -> list[ManagedStoragePool]:
        """
        Return all node bindings in ``cluster_id`` sharing ``shared_key``.

        :param cluster_id: cluster UUID.
        :param shared_key: canonical NFS shared storage key.
        :return: All node bindings in ``cluster_id`` sharing ``shared_key``.
        """
        stmt = select(ManagedStoragePool).where(
            ManagedStoragePool.cluster_id == cluster_id,
            ManagedStoragePool.shared_key == shared_key,
        )
        return list(await self._session.scalars(stmt))

    async def upsert_observed_pool(
        self,
        node_id: UUID,
        result: HostPoolResult,
        *,
        shared_key: str | None,
        now: datetime,
    ) -> StoragePool:
        """
        Insert or update a ``StoragePool`` row immediately after creating a host pool.

        :param node_id: host node UUID.
        :param result: agent pool summary.
        :param shared_key: optional canonical shared NFS key.
        :param now: observation timestamp.
        """
        existing = await self.get_pool_by_node_uuid(node_id, result.uuid)
        row = existing
        if row is None:
            row = StoragePool(node_id=node_id, pool_uuid=result.uuid, first_seen_at=now)
            self._session.add(row)

        row.name = result.name
        row.type = result.pool_type
        row.state = result.state.lower()

        row.capacity_bytes = result.capacity_bytes
        row.allocation_bytes = result.allocation_bytes
        row.available_bytes = result.available_bytes

        row.target_path = result.target_path
        row.shared_key = shared_key
        await self._session.flush()
        return row

    async def find_shared_pool_on_node(self, node_id: UUID, shared_key: str) -> StoragePool | None:
        """
        Find a running ``StoragePool`` on ``node_id`` matching ``shared_key``.

        :param node_id: target node UUID.
        :param shared_key: canonical NFS shared key.
        :return: A running ``StoragePool`` on ``node_id`` matching ``shared_key``.
        """
        stmt = select(StoragePool).where(
            StoragePool.node_id == node_id,
            StoragePool.shared_key == shared_key,
            StoragePool.state == "running",
        )
        return await self._session.scalar(stmt)

    async def list_policies(self) -> list[StoragePolicy]:
        """
        List all storage policies ordered by name.

        :return: All storage policies ordered by name.
        """
        return list(await self._session.scalars(select(StoragePolicy).order_by(StoragePolicy.name)))

    async def get_policy(self, policy_id: UUID) -> StoragePolicy | None:
        """
        Fetch a storage policy by primary key.

        :param policy_id: policy UUID.
        :return: A storage policy by primary key.
        """
        return await self._session.get(StoragePolicy, policy_id)

    async def policy_name_taken(self, name: str) -> bool:
        """
        Tell whether ``name`` is already used by an existing storage policy (case-insensitive).

        :param name: candidate policy name.
        """
        stmt = select(StoragePolicy.id).where(func.lower(StoragePolicy.name) == name.lower())
        return await self._session.scalar(stmt) is not None

    async def add_policy(self, policy: StoragePolicy) -> None:
        """
        Persist a new storage policy.

        :param policy: ORM row.
        """
        self._session.add(policy)
        await self._session.flush()

    async def delete_policy(self, policy: StoragePolicy) -> None:
        """
        Remove a storage policy.

        :param policy: ORM row.
        """
        await self._session.delete(policy)

    async def get_pool_by_node_uuid(self, node_id: UUID, pool_uuid: UUID) -> StoragePool | None:
        """
        Look up an observed storage pool row on ``node_id`` by libvirt ``pool_uuid``.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        stmt = select(StoragePool).where(StoragePool.node_id == node_id, StoragePool.pool_uuid == pool_uuid)
        return await self._session.scalar(stmt)

    async def find_node_by_pool_uuid(self, node_id: UUID, pool_uuid: UUID) -> StoragePool | None:
        """
        Return the storage pool row when ``node_id`` observes ``pool_uuid`` in ``running`` state.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :return: The storage pool row when ``node_id`` observes ``pool_uuid`` in ``running`` state.
        """
        stmt = select(StoragePool).where(
            StoragePool.node_id == node_id, StoragePool.pool_uuid == pool_uuid, StoragePool.state == "running"
        )
        return await self._session.scalar(stmt)

    async def has_active_storage_pool(self) -> bool:
        """
        Return whether at least one non-revoked node reports a running libvirt storage pool.

        :return: Whether at least one non-revoked node reports a running libvirt storage pool.
        """
        stmt = (
            select(StoragePool.id)
            .join(Node, Node.id == StoragePool.node_id)
            .where(Node.revoked.is_(False), StoragePool.state == "running")
            .limit(1)
        )
        return await self._session.scalar(stmt) is not None

    async def get_disk_by_id(self, disk_id: UUID) -> VirtualDisk | None:
        """
        Fetch a managed virtual disk row by primary key.

        :param disk_id: virtual disk UUID.
        :return: A managed virtual disk row by primary key.
        """
        return await self._session.get(VirtualDisk, disk_id)

    async def lock_vm_disk(self, project_id: UUID, vm_id: UUID, disk_id: UUID) -> VirtualDisk | None:
        """
        Lock and return one owned disk of ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param disk_id: virtual disk UUID.
        """
        stmt = select(VirtualDisk).where(
            VirtualDisk.id == disk_id,
            VirtualDisk.project_id == project_id,
            VirtualDisk.vm_id == vm_id,
        )
        return await self._session.scalar(stmt.with_for_update())

    async def list_ova_exports(self, project_id: UUID, vm_id: UUID) -> list[OvaExport]:
        """
        List OVA exports of a project VM newest first.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :return: The list of oVA exports of a project VM newest first.
        """
        stmt = (
            select(OvaExport)
            .where(OvaExport.project_id == project_id, OvaExport.vm_id == vm_id)
            .order_by(OvaExport.created_at.desc(), OvaExport.id)
        )
        return list(await self._session.scalars(stmt))

    async def get_ova_export(self, project_id: UUID, vm_id: UUID, export_id: UUID) -> OvaExport | None:
        """
        Fetch one OVA export owned by ``(project_id, vm_id)``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param export_id: OVA export UUID.
        :return: One OVA export owned by ``(project_id, vm_id)``.
        """
        stmt = select(OvaExport).where(
            OvaExport.id == export_id,
            OvaExport.project_id == project_id,
            OvaExport.vm_id == vm_id,
        )
        return await self._session.scalar(stmt)

    async def get_ova_export_by_id(self, export_id: UUID) -> OvaExport | None:
        """
        Fetch an OVA export by primary key for task settlement.

        :param export_id: OVA export UUID.
        :return: An OVA export by primary key for task settlement.
        """
        return await self._session.get(OvaExport, export_id)

    async def add_ova_export(self, export: OvaExport) -> None:
        """
        Persist a newly queued OVA export record.

        :param export: ORM row.
        """
        self._session.add(export)
        await self._session.flush()

    async def delete_ova_export(self, export: OvaExport) -> None:
        """
        Delete an OVA export record.

        :param export: ORM row.
        """
        await self._session.delete(export)

    async def get_setting(self, key: str) -> PlatformSetting | None:
        """
        Fetch one persisted platform setting by key.

        :param key: setting identifier.
        :return: One persisted platform setting by key.
        """
        return await self._session.get(PlatformSetting, key)

    async def set_setting(self, key: str, value: str) -> PlatformSetting:
        """
        Create or update one persisted platform setting by key.

        :param key: setting identifier.
        :param value: serialized string value.
        """
        existing = await self._session.get(PlatformSetting, key)
        if existing is not None:
            existing.value = value
            await self._session.flush()
            return existing

        row = PlatformSetting(key=key, value=value)
        self._session.add(row)
        await self._session.flush()
        return row
