"""
Networking, storage, OVA, and host lifecycle/resilience RPC methods for ``AgentClient``.
"""

from collections.abc import AsyncIterator
from uuid import UUID

import httpx

from virtbyte_backend.integrations.agent.base import (
    IMAGE_UPLOAD_TIMEOUT,
    AgentAddress,
    AgentClientBase,
    RpcRequest,
    RpcResponse,
)
from virtbyte_backend.integrations.agent.transport import AgentError, error_summary
from virtbyte_contracts.agent import (
    BONDS_PATH,
    DISK_IO_TUNE_PATH,
    DISK_RECLAIM_PATH,
    FLOATING_IPS_PATH,
    HOST_EVACUATE_PATH,
    HOST_FENCE_PATH,
    HOST_MIGRATION_PREPARE_PATH,
    HOST_PATCH_PATH,
    NETWORKS_PATH,
    OVA_PATH,
    SECURITY_GROUPS_PATH,
    STORAGE_POOLS_PATH,
    STORAGE_SOURCES_PATH,
)
from virtbyte_contracts.host_lifecycle import (
    HostEvacuateRequest,
    HostEvacuateResult,
    HostPatchApplySpec,
    HostPatchInfo,
    HostPatchResult,
)
from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    HostBondResult,
    HostNetworkResult,
    SecurityGroupSpec,
    VirtualNetworkCreateSpec,
)
from virtbyte_contracts.resilience import (
    HostFenceRequest,
    HostFenceResult,
    MigrationPrepareResult,
    MigrationPrepareSpec,
)
from virtbyte_contracts.storage import (
    DiskIoTuneResult,
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    HostPoolResult,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
    VolumeCreateSpec,
    VolumeEntry,
)

__all__ = ["InfraAgentMixin"]


class InfraAgentMixin(AgentClientBase):
    """
    Agent calls for networks, bonds, storage pools/volumes, OVA archives, and host operations.
    """

    async def define_network(self, endpoint: str, *, pin: bytes, spec: VirtualNetworkCreateSpec) -> HostNetworkResult:
        """
        Define or update a libvirt virtual network on a capable host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: typed network definition.
        :raises AgentError: on transport, pin or validation failure.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", NETWORKS_PATH, body=spec.model_dump_json()),
            RpcResponse(HostNetworkResult, "network result"),
        )

    async def delete_network(self, endpoint: str, *, pin: bytes, network_uuid: UUID) -> None:
        """
        Destroy and undefine a libvirt virtual network on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param network_uuid: libvirt network UUID.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{NETWORKS_PATH}/{network_uuid}"))

    async def define_security_group(self, endpoint: str, *, pin: bytes, spec: SecurityGroupSpec) -> None:
        """
        Install or replace a libvirt nwfilter matching ``spec`` on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: typed security group rules.
        """
        await self._send(
            AgentAddress(endpoint, pin), RpcRequest("POST", SECURITY_GROUPS_PATH, body=spec.model_dump_json())
        )

    async def delete_security_group(self, endpoint: str, *, pin: bytes, name: str) -> None:
        """
        Remove a libvirt nwfilter by name from a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param name: filter name.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{SECURITY_GROUPS_PATH}/{name}"))

    async def define_bond(self, endpoint: str, *, pin: bytes, spec: HostBondCreateSpec) -> HostBondResult:
        """
        Define and activate a Linux link bond interface on a capable host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: typed host bond specification.
        :raises AgentError: on transport, pin or validation failure.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", BONDS_PATH, body=spec.model_dump_json()),
            RpcResponse(HostBondResult, "bond result"),
        )

    async def delete_bond(self, endpoint: str, *, pin: bytes, name: str) -> None:
        """
        Destroy and undefine a host link bond interface on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param name: bond interface name.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{BONDS_PATH}/{name}"))

    async def sync_floating_ip(self, endpoint: str, *, pin: bytes, spec: FloatingIpSyncSpec) -> None:
        """
        Synchronize a floating IP nwfilter binding or unbinding on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: floating IP synchronization payload.
        """
        await self._send(
            AgentAddress(endpoint, pin), RpcRequest("POST", FLOATING_IPS_PATH, body=spec.model_dump_json())
        )

    async def define_storage_pool(self, endpoint: str, *, pin: bytes, spec: StoragePoolCreateSpec) -> HostPoolResult:
        """
        Create or reconcile a libvirt storage pool on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: typed pool definition.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", STORAGE_POOLS_PATH, body=spec.model_dump_json()),
            RpcResponse(HostPoolResult, "storage pool result"),
        )

    async def refresh_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> HostPoolResult:
        """
        Refresh a storage pool on a host agent and return updated usage metrics.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: libvirt pool UUID.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{STORAGE_POOLS_PATH}/{pool_uuid}/refresh"),
            RpcResponse(HostPoolResult, "storage pool result"),
        )

    async def delete_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> None:
        """
        Destroy and undefine a storage pool on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: libvirt pool UUID.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{STORAGE_POOLS_PATH}/{pool_uuid}"))

    async def list_pool_volumes(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> list[VolumeEntry]:
        """
        List volumes inside a host storage pool (datastore browser).

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :return: The list of volumes inside a host storage pool (datastore browser).
        """
        return await self._request_list(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes"),
            RpcResponse(list[VolumeEntry], "volume listing"),
        )

    async def create_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCreateSpec
    ) -> VolumeEntry:
        """
        Create a blank storage volume inside a host storage pool.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param spec: typed volume descriptor.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes", body=spec.model_dump_json()),
            RpcResponse(VolumeEntry, "volume result"),
        )

    async def delete_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, wipe: bool = False
    ) -> None:
        """
        Delete an unattached volume inside a host storage pool.

        :param address: agent origin and certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        :param wipe: wipe volume contents before deleting.
        """
        params = {"wipe": "true"} if wipe else None
        path = f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/{volume_name}"
        await self._send(address, RpcRequest("DELETE", path, params=params))

    async def read_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> bytes:
        """
        Download a completed OVA archive from the agent OVA store over mTLS.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param export_id: OVA export UUID.
        """
        client = await self._client(endpoint, pin, traffic="bulk")
        url = f"{endpoint.rstrip('/')}{OVA_PATH}/{export_id}"
        try:
            response = await client.get(url, timeout=self._timeouts(IMAGE_UPLOAD_TIMEOUT))
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise AgentError(f"OVA download failed: {error_summary(error)}") from error

        return response.content

    async def open_ova_export_stream(self, endpoint: str, *, pin: bytes, export_id: UUID) -> AsyncIterator[bytes]:
        """
        Open a streaming OVA archive download from the agent OVA store over mTLS.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param export_id: OVA export UUID.
        """
        return await self._open_stream(endpoint, pin, f"{OVA_PATH}/{export_id}", error_prefix="OVA download failed")

    async def delete_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> None:
        """
        Delete an OVA archive from the agent OVA store.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param export_id: OVA export UUID.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{OVA_PATH}/{export_id}"))

    async def discover_storage_sources(
        self, endpoint: str, *, pin: bytes, spec: StorageSourceDiscoverSpec
    ) -> list[StorageSourceEntry]:
        """
        Discover NFS exports, iSCSI IQNs, or LVM volume groups on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: query specification.
        """
        return await self._request_list(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{STORAGE_SOURCES_PATH}/discover", body=spec.model_dump_json()),
            RpcResponse(list[StorageSourceEntry], "storage source discovery"),
        )

    async def apply_disk_io_tune(self, endpoint: str, *, pin: bytes, spec: DiskIoTuneSpec) -> DiskIoTuneResult:
        """
        Apply per-disk I/O QoS throttles via the host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: disk target and QoS parameters.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("PUT", DISK_IO_TUNE_PATH, body=spec.model_dump_json()),
            RpcResponse(DiskIoTuneResult, "disk IO tune result"),
        )

    async def reclaim_disk_filesystems(self, endpoint: str, *, pin: bytes, spec: DiskReclaimSpec) -> DiskReclaimResult:
        """
        Execute guest filesystem TRIM/UNMAP discard on the host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: target domain UUID and mount point options.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", DISK_RECLAIM_PATH, body=spec.model_dump_json()),
            RpcResponse(DiskReclaimResult, "disk reclaim result"),
        )

    async def evacuate_host(self, endpoint: str, *, pin: bytes, spec: HostEvacuateRequest) -> HostEvacuateResult:
        """
        Drain and shut down running guests on a host agent entering maintenance.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: drain timeout and live migration options.
        :raises AgentError: if evacuation fails or cannot be parsed.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", HOST_EVACUATE_PATH, body=spec.model_dump_json()),
            RpcResponse(HostEvacuateResult, "host evacuate response"),
        )

    async def get_host_patches(self, endpoint: str, *, pin: bytes) -> HostPatchInfo:
        """
        Inspect available packages and reboot requirement on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :raises AgentError: if the agent is unreachable or returns invalid JSON.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", HOST_PATCH_PATH),
            RpcResponse(HostPatchInfo, "host patch info"),
        )

    async def apply_host_patches(self, endpoint: str, *, pin: bytes, spec: HostPatchApplySpec) -> HostPatchResult:
        """
        Trigger patch application on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: package selection and reboot policy.
        :raises AgentError: if patch application fails or returns invalid JSON.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", HOST_PATCH_PATH, body=spec.model_dump_json()),
            RpcResponse(HostPatchResult, "host patch result"),
        )

    async def prepare_migration(
        self, endpoint: str, *, pin: bytes, spec: MigrationPrepareSpec
    ) -> MigrationPrepareResult:
        """
        Ask a destination host agent to verify readiness for an incoming live migration.

        :param endpoint: destination agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: migration preparation payload.
        :raises AgentError: if destination check fails or returns invalid JSON.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", HOST_MIGRATION_PREPARE_PATH, body=spec.model_dump_json()),
            RpcResponse(MigrationPrepareResult, "migration prepare result"),
        )

    async def fence_host(self, endpoint: str, *, pin: bytes, request: HostFenceRequest) -> HostFenceResult:
        """
        Ask a host agent to fence active workloads cleanly before HA restarts.

        :param endpoint: target agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param request: fence mode, reason and dry-run toggle.
        :raises AgentError: if fencing fails or returns invalid JSON.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", HOST_FENCE_PATH, body=request.model_dump_json()),
            RpcResponse(HostFenceResult, "host fence response"),
        )
