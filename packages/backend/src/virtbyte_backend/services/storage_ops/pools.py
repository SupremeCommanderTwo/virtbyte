"""
Host storage pool administration, datastore volume browser, and storage policy management.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import (
    InvalidRequestError,
    NodeUnavailableError,
    StoragePolicyExistsError,
    StoragePolicyNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import StoragePolicy
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.schemas.storage_ops import (
    CloneVolumeRequest,
    CreateStoragePolicyRequest,
    CreateStoragePoolRequest,
    CreateVolumeRequest,
    ManagedStoragePoolView,
    PullPoolVolumeRequest,
    ResizeVolumeRequest,
    StoragePolicyView,
)
from virtbyte_backend.services.storage_ops.port import GIB, StorageSupport
from virtbyte_backend.services.storage_ops.shared_pools import (
    PoolDefinition,
    apply_pool_on_node,
    canonical_shared_key,
    create_shared_cluster_pool,
    delete_shared_cluster_pool,
    reconcile_cluster_pools,
)
from virtbyte_contracts.storage import (
    HostPoolResult,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    VolumeCloneSpec,
    VolumeCreateSpec,
    VolumeEntry,
    VolumeResizeSpec,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["PoolOpsCoordinator"]


class PoolOpsCoordinator:
    """
    Manages libvirt storage pools, host pool volumes, and storage placement policies.
    """

    def __init__(self, ops: StorageOpsRepository, support: StorageSupport, *, clock: Clock | None = None) -> None:
        """
        Initialise the pool and policy coordinator.

        :param ops: storage operations repository.
        :param support: shared node and agent guards.
        :param clock: optional UTC clock source.
        """
        self._ops = ops
        self._support = support
        self._clock = clock

    async def list_managed_pools(self, node_id: UUID | None = None) -> list[ManagedStoragePoolView]:
        """
        List managed host storage pools defined through the control plane.

        :param node_id: optional host node filter.
        :return: The list of managed host storage pools defined through the control plane.
        """
        return [ManagedStoragePoolView.of(p) for p in await self._ops.list_managed_pools(node_id)]

    async def create_pool(self, body: CreateStoragePoolRequest) -> ManagedStoragePoolView:
        """
        Define, start and record a libvirt storage pool on one host or across a whole cluster.

        :param body: pool specification and node or cluster target.
        """
        client = self._support.require_agents()
        if body.shared:
            return await create_shared_cluster_pool(self._ops, client, body, self._clock)

        if body.node_id is None:
            raise InvalidRequestError("node_id is required when shared is False")

        node = await self._support.require_storage_node(body.node_id)
        spec = StoragePoolCreateSpec.model_validate(body.model_dump(exclude={"node_id", "cluster_id", "shared"}))
        now = self._clock() if self._clock is not None else datetime.now(UTC)
        return await apply_pool_on_node(
            self._ops,
            client,
            node,
            PoolDefinition(spec, None, canonical_shared_key(spec), now),
        )

    async def reconcile_cluster_pools(self, cluster_id: UUID) -> list[ManagedStoragePoolView]:
        """
        Roll out any cluster-shared NFS pools to online nodes in ``cluster_id`` missing them.

        :param cluster_id: target cluster UUID.
        """
        return await reconcile_cluster_pools(self._ops, self._support.require_agents(), cluster_id, self._clock)

    async def refresh_pool(self, node_id: UUID, pool_uuid: UUID) -> HostPoolResult:
        """
        Refresh a storage pool on ``node_id`` and return updated usage metrics.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        node = await self._support.require_storage_node(node_id)
        try:
            return await self._support.require_agents().refresh_storage_pool(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def delete_pool(self, node_id: UUID, pool_uuid: UUID, *, all_nodes: bool = False) -> None:
        """
        Destroy and undefine a managed storage pool on ``node_id`` or across its whole cluster.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param all_nodes: when ``True``, also remove sibling shared cluster pool bindings.
        """
        client = self._support.require_agents()
        record = await self._ops.get_managed_pool(node_id, pool_uuid)
        cluster_id = record.cluster_id if (all_nodes and record is not None) else None
        if cluster_id is not None and record is not None:
            node_map = {n.id: n for n in await self._ops.list_cluster_nodes(cluster_id)}
            await delete_shared_cluster_pool(self._ops, client, node_map, record)
            return

        node = await self._support.require_storage_node(node_id)
        try:
            await client.delete_storage_pool(node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        if record is not None:
            await self._ops.delete_managed_pool(record)

    async def list_volumes(self, node_id: UUID, pool_uuid: UUID) -> list[VolumeEntry]:
        """
        Browse volumes inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        """
        node = await self._support.require_storage_node(node_id)
        try:
            return await self._support.require_agents().list_pool_volumes(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def create_volume(self, node_id: UUID, pool_uuid: UUID, body: CreateVolumeRequest) -> VolumeEntry:
        """
        Create a blank volume inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param body: volume name, capacity GiB and format.
        """
        node = await self._support.require_storage_node(node_id)
        spec = VolumeCreateSpec(name=body.name, capacity_bytes=body.capacity_gib * GIB, format=body.format)
        try:
            return await self._support.require_agents().create_pool_volume(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def delete_volume(self, node_id: UUID, pool_uuid: UUID, volume_name: str, *, wipe: bool = False) -> None:
        """
        Delete an unattached volume inside a host storage pool.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        :param wipe: wipe volume contents before deleting.
        """
        node = await self._support.require_storage_node(node_id)
        try:
            await self._support.require_agents().delete_pool_volume(
                AgentAddress(node.endpoint, node.certificate_sha256),
                pool_uuid=pool_uuid,
                volume_name=volume_name,
                wipe=wipe,
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def upload_volume(
        self,
        node_id: UUID,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Stream uploaded bytes straight into a host libvirt storage pool volume via the agent.

        :param node_id: host node UUID.
        :param spec: destination, declared length and upload validation options.
        :param chunks: request body stream.
        """
        node = await self._support.require_storage_node(node_id)
        try:
            return await self._support.require_agents().upload_pool_volume_content(
                AgentAddress(node.endpoint, node.certificate_sha256), spec, chunks
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def download_volume(self, node_id: UUID, pool_uuid: UUID, volume_name: str) -> AsyncIterator[bytes]:
        """
        Stream volume content from a host libvirt pool via the agent.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume filename.
        """
        node = await self._support.require_storage_node(node_id)
        try:
            return await self._support.require_agents().open_pool_volume_stream(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid, volume_name=volume_name
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def clone_volume(self, node_id: UUID, pool_uuid: UUID, body: CloneVolumeRequest) -> VolumeEntry:
        """
        Clone a libvirt pool volume into ``pool_uuid`` on ``node_id``.

        :param node_id: host node UUID.
        :param pool_uuid: target libvirt pool UUID.
        :param body: clone source and target parameters.
        """
        node = await self._support.require_storage_node(node_id)
        spec = VolumeCloneSpec(
            target_volume_name=body.target_volume_name,
            source_volume_name=body.source_volume_name,
            source_pool_uuid=body.source_pool_uuid,
            format=body.format,
        )
        try:
            return await self._support.require_agents().clone_pool_volume(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def resize_volume(
        self, node_id: UUID, pool_uuid: UUID, volume_name: str, body: ResizeVolumeRequest
    ) -> VolumeEntry:
        """
        Resize a libvirt pool volume on ``node_id``.

        :param node_id: host node UUID.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume filename.
        :param body: target capacity in GiB.
        """
        node = await self._support.require_storage_node(node_id)
        spec = VolumeResizeSpec(capacity_bytes=body.capacity_gib * GIB)
        try:
            return await self._support.require_agents().resize_pool_volume(
                AgentAddress(node.endpoint, node.certificate_sha256),
                pool_uuid=pool_uuid,
                volume_name=volume_name,
                spec=spec,
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def pull_volume_from_url(
        self, node_id: UUID, pool_uuid: UUID, body: PullPoolVolumeRequest
    ) -> VolumeUploadResult:
        """
        Ask host agent ``node_id`` to pull a remote HTTP(S) image or ISO straight into ``pool_uuid``.

        :param node_id: host node UUID.
        :param pool_uuid: target libvirt pool UUID.
        :param body: source URL, volume name, media kind and optional checksum/byte count.
        """
        node = await self._support.require_storage_node(node_id)
        spec = PoolUrlPullSpec.model_validate(body.model_dump())
        try:
            return await self._support.require_agents().pull_pool_volume_from_url(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def has_active_pool(self) -> bool:
        """
        Return whether at least one non-revoked node has a running libvirt storage pool.

        :return: Whether at least one non-revoked node has a running libvirt storage pool.
        """
        return await self._ops.has_active_storage_pool()

    async def list_policies(self) -> list[StoragePolicyView]:
        """
        List all configured storage policies.

        :return: All configured storage policies.
        """
        return [StoragePolicyView.of(p) for p in await self._ops.list_policies()]

    async def create_policy(self, body: CreateStoragePolicyRequest) -> StoragePolicyView:
        """
        Create a named storage placement and tuning policy.

        :param body: storage policy configuration.
        """
        if await self._ops.policy_name_taken(body.name):
            raise StoragePolicyExistsError(body.name)

        policy = StoragePolicy(
            name=body.name,
            description=body.description,
            pool_types=list(body.pool_types),
            disk_cache=body.disk_cache,
            disk_discard=body.disk_discard,
            read_iops_sec=body.read_iops_sec,
            write_iops_sec=body.write_iops_sec,
        )
        await self._ops.add_policy(policy)
        return StoragePolicyView.of(policy)

    async def delete_policy(self, policy_id: UUID) -> None:
        """
        Delete a storage policy by id.

        :param policy_id: policy UUID.
        """
        policy = await self._ops.get_policy(policy_id)
        if policy is None:
            raise StoragePolicyNotFoundError(str(policy_id))

        await self._ops.delete_policy(policy)
