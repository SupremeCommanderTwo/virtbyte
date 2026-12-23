"""
Facade service for host storage pools, datastore volumes, policies, ISO library, disk moves, and OVA.
"""

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.runtime_settings import open_image_store_for_config
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.storage_ops import (
    CreateStoragePolicyRequest,
    CreateStoragePoolRequest,
    CreateVolumeRequest,
    IsoAttachRequest,
    IsoImageView,
    IsoReserveRequest,
    ManagedStoragePoolView,
    StoragePolicyView,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.storage_ops.disk_move import DiskMoveCoordinator, DiskMoveInput
from virtbyte_backend.services.storage_ops.isos import IsoLibraryCoordinator
from virtbyte_backend.services.storage_ops.ova import OvaCoordinator
from virtbyte_backend.services.storage_ops.pools import PoolOpsCoordinator
from virtbyte_backend.services.storage_ops.port import StorageRuntime, StorageSupport
from virtbyte_contracts.storage import HostPoolResult, VolumeEntry

__all__ = ["StorageOpsService"]


class StorageOpsService:
    """
    Platform storage orchestration across host pools, policies, ISO library, disk moves and OVA archives.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        runtime: StorageRuntime,
    ) -> None:
        """
        Create the storage operations service.

        :param session: request database session.
        :param admission: node readiness and task queueing helpers.
        :param management: stopped-VM layout helpers.
        :param runtime: clock and configured storage resources.
        """
        ops = StorageOpsRepository(session)
        self._ops = ops

        nodes = NodeRepository(session)

        support = StorageSupport(nodes, runtime.agents, runtime.store)
        self._pools = PoolOpsCoordinator(ops, support, clock=runtime.clock)
        self._isos = IsoLibraryCoordinator(session, admission, management, support)
        self._disk_move = DiskMoveCoordinator(session, admission, management, self._isos)
        self._ova = OvaCoordinator(session, admission, management, support)

    @property
    def pools(self) -> PoolOpsCoordinator:
        """
        Return the storage pool and volume operations coordinator.

        :return: The storage pool and volume operations coordinator.
        """
        return self._pools

    @property
    def isos(self) -> IsoLibraryCoordinator:
        """
        Return the project ISO library coordinator.

        :return: The project ISO library coordinator.
        """
        return self._isos

    @property
    def ova(self) -> OvaCoordinator:
        """
        Return the OVA import and export coordinator.

        :return: The OVA import and export coordinator.
        """
        return self._ova

    async def list_managed_pools(self, node_id: UUID | None = None) -> list[ManagedStoragePoolView]:
        """
        List managed host storage pools defined through the control plane.

        :param node_id: optional host node filter.
        :return: The list of managed host storage pools defined through the control plane.
        """
        return await self._pools.list_managed_pools(node_id)

    async def create_pool(self, body: CreateStoragePoolRequest) -> ManagedStoragePoolView:
        """
        Define, start and record a libvirt storage pool on a storage-admin capable host.

        :param body: pool specification and target host ``node_id``.
        """
        return await self._pools.create_pool(body)

    async def refresh_pool(self, node_id: UUID, pool_uuid: UUID) -> HostPoolResult:
        """
        Refresh a storage pool on ``node_id`` and return updated usage metrics.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        return await self._pools.refresh_pool(node_id, pool_uuid)

    async def delete_pool(self, node_id: UUID, pool_uuid: UUID, *, all_nodes: bool = False) -> None:
        """
        Destroy and undefine a managed storage pool on ``node_id`` or across its whole cluster.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param all_nodes: remove cluster-shared bindings across all cluster nodes when ``True``.
        """
        await self._pools.delete_pool(node_id, pool_uuid, all_nodes=all_nodes)

    async def reconcile_cluster_pools(self, cluster_id: UUID) -> list[ManagedStoragePoolView]:
        """
        Ensure every storage-capable node in ``cluster_id`` mounts all shared NFS pools.

        :param cluster_id: cluster UUID.
        """
        return await self._pools.reconcile_cluster_pools(cluster_id)

    async def list_volumes(self, node_id: UUID, pool_uuid: UUID) -> list[VolumeEntry]:
        """
        Browse volumes inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        return await self._pools.list_volumes(node_id, pool_uuid)

    async def create_volume(self, node_id: UUID, pool_uuid: UUID, body: CreateVolumeRequest) -> VolumeEntry:
        """
        Create a blank volume inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param body: volume name, capacity GiB and format.
        """
        return await self._pools.create_volume(node_id, pool_uuid, body)

    async def delete_volume(self, node_id: UUID, pool_uuid: UUID, volume_name: str, *, wipe: bool = False) -> None:
        """
        Delete an unattached volume inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        :param wipe: wipe volume contents before deleting.
        """
        await self._pools.delete_volume(node_id, pool_uuid, volume_name, wipe=wipe)

    async def list_policies(self) -> list[StoragePolicyView]:
        """
        List all configured storage policies.

        :return: All configured storage policies.
        """
        return await self._pools.list_policies()

    async def create_policy(self, body: CreateStoragePolicyRequest) -> StoragePolicyView:
        """
        Create a named storage placement and tuning policy.

        :param body: storage policy configuration.
        """
        return await self._pools.create_policy(body)

    async def delete_policy(self, policy_id: UUID) -> None:
        """
        Delete a storage policy by id.

        :param policy_id: policy UUID.
        """
        await self._pools.delete_policy(policy_id)

    async def list_isos(self, project_id: UUID) -> list[IsoImageView]:
        """
        List project ISO library entries.

        :param project_id: project UUID.
        :return: The list of project ISO library entries.
        """
        return await self._isos.list_isos(project_id)

    async def reserve_iso(self, project_id: UUID, body: IsoReserveRequest) -> IsoImageView:
        """
        Reserve metadata for uploading an ISO file into a project's ISO library.

        :param project_id: project UUID.
        :param body: ISO name, declared SHA-256 and exact size in bytes.
        """
        return await self._isos.reserve_iso(project_id, body)

    async def upload_iso(
        self, project_id: UUID, iso_id: UUID, chunks: AsyncIterator[bytes], declared_length: int
    ) -> IsoImageView:
        """
        Receive and verify an ISO file upload, marking the ISO library entry ``READY``.

        :param project_id: project UUID.
        :param iso_id: reserved ISO UUID.
        :param chunks: request body stream.
        :param declared_length: HTTP ``Content-Length``.
        """
        return await self._isos.upload_iso(project_id, iso_id, chunks, declared_length)

    async def delete_iso(self, project_id: UUID, iso_id: UUID) -> None:
        """
        Remove an ISO library entry and delete its stored file if present.

        :param project_id: project UUID.
        :param iso_id: ISO image UUID.
        """
        await self._isos.delete_iso(project_id, iso_id)

    async def attach_iso(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: IsoAttachRequest,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Mount or eject an ISO library image via a durable ``CONFIGURE`` task, including live media changes.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        return await self._isos.attach_iso(project_id, vm_id, body=body, context=context)

    async def move_disk(
        self,
        vm_ref: VmRef,
        disk_id: UUID,
        *,
        body: DiskMoveInput,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Move an owned virtual disk onto another same-node storage pool (offline or live).
        :param vm_ref: project-scoped VM identity.

        :param disk_id: virtual disk UUID.
        :param body: disk move destination and execution options.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        return await self._disk_move.move_disk(
            vm_ref,
            disk_id,
            body=body,
            context=context,
        )

    async def configure_image_store(self, raw_path: str) -> ImageStore:
        """
        Validate, initialise, and persist an absolute private directory for backend image/ISO storage.

        :param raw_path: filesystem path string supplied by a platform admin.
        :raises InvalidRequestError: if the path cannot safely host a private ``ImageStore``.
        """
        store = open_image_store_for_config(raw_path)
        await self._ops.set_setting("image_dir", str(store.root))
        return store
