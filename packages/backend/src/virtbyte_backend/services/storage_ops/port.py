"""
Agent port protocol and shared node/store resolution helpers for storage operations.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.errors import ImageStorageMissingError, NodeNotFoundError, NodeUnavailableError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import Node
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.storage import (
    AgentOvaImportResult,
    DiskIoTuneResult,
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    HostPoolResult,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
    VolumeCloneSpec,
    VolumeCreateSpec,
    VolumeEntry,
    VolumeResizeSpec,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["GIB", "StorageAgentPort", "StorageRuntime", "StorageSupport"]

GIB: Final[int] = 1 << 30


class StorageAgentPort(Protocol):
    """
    mTLS agent calls for host storage pool administration, volume browsing and OVA downloads.
    """

    async def define_storage_pool(self, endpoint: str, *, pin: bytes, spec: StoragePoolCreateSpec) -> HostPoolResult:
        """
        Define or reconcile a libvirt storage pool on a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: typed pool definition.
        """
        ...

    async def refresh_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> HostPoolResult:
        """
        Refresh a storage pool on a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: libvirt pool UUID.
        """
        ...

    async def delete_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> None:
        """
        Destroy and undefine a storage pool on a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: libvirt pool UUID.
        """
        ...

    async def list_pool_volumes(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> list[VolumeEntry]:
        """
        List volumes inside a host storage pool.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: libvirt pool UUID.
        :return: The list of volumes inside a host storage pool.
        """
        ...

    async def create_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCreateSpec
    ) -> VolumeEntry:
        """
        Create a blank storage volume inside a host storage pool.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: libvirt pool UUID.
        :param spec: typed volume descriptor.
        """
        ...

    async def delete_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, wipe: bool = False
    ) -> None:
        """
        Delete a volume inside a host storage pool.

        :param address: agent origin and certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        :param wipe: wipe volume data before deletion.
        """
        ...

    async def upload_pool_volume_content(
        self,
        address: AgentAddress,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Stream bytes into a libvirt pool volume with optional agent-side image validation.

        :param address: agent origin and certificate pin.
        :param spec: destination, declared length and upload validation options.
        :param chunks: incoming async byte stream.
        """
        ...

    async def open_pool_volume_stream(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, volume_name: str
    ) -> AsyncIterator[bytes]:
        """
        Open a streaming download of a libvirt storage pool volume over mTLS.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        """
        ...

    async def clone_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCloneSpec
    ) -> VolumeEntry:
        """
        Clone an existing libvirt pool volume inside or across pools on a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: target libvirt pool UUID.
        :param spec: source pool/volume and target volume name.
        """
        ...

    async def resize_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, spec: VolumeResizeSpec
    ) -> VolumeEntry:
        """
        Resize an existing libvirt pool volume on a host agent.

        :param address: agent origin and certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume filename.
        :param spec: target volume capacity in bytes.
        """
        ...

    async def pull_pool_volume_from_url(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: PoolUrlPullSpec
    ) -> VolumeUploadResult:
        """
        Pull a remote HTTP(S) image or ISO straight into ``pool_uuid`` on the agent host.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param pool_uuid: target libvirt pool UUID.
        :param spec: source URL, volume name, media kind and optional checksum/size guards.
        """
        ...

    async def import_ova_to_pool(
        self,
        address: AgentAddress,
        *,
        pool_uuid: UUID,
        stream: UploadStream[int],
        volume_name: str | None = None,
    ) -> AgentOvaImportResult:
        """
        Stream an OVA archive to the host agent for OVF parsing, conversion, and pool upload.

        :param address: agent origin and certificate pin.
        :param pool_uuid: target libvirt pool UUID.
        :param stream: incoming OVA stream and declared length.
        :param volume_name: optional target qcow2 volume filename.
        """
        ...

    async def read_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> bytes:
        """
        Download a completed OVA archive from an agent OVA store.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param export_id: OVA export UUID.
        """
        ...

    async def delete_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> None:
        """
        Delete a completed OVA archive from an agent OVA store.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param export_id: OVA export UUID.
        """
        ...

    async def discover_storage_sources(
        self, endpoint: str, *, pin: bytes, spec: StorageSourceDiscoverSpec
    ) -> list[StorageSourceEntry]:
        """
        Discover available backend storage sources (NFS/iSCSI/LVM) on a host node.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: target pool backend kind and optional host/port.
        """
        ...

    async def apply_disk_io_tune(self, endpoint: str, *, pin: bytes, spec: DiskIoTuneSpec) -> DiskIoTuneResult:
        """
        Push per-disk I/O QoS caps to libvirt on the host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: domain UUID, disk target, and IOPS/throughput limits.
        """
        ...

    async def reclaim_disk_filesystems(self, endpoint: str, *, pin: bytes, spec: DiskReclaimSpec) -> DiskReclaimResult:
        """
        Run guest filesystem TRIM/UNMAP discard on the host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: domain UUID and optional mount point filter.
        """
        ...


@dataclass(frozen=True, slots=True)
class StorageRuntime:
    """
    Clock and optional artifact storage resources of the control plane.
    """

    clock: Clock
    agents: StorageAgentPort | None = None
    store: ImageStore | None = None


class StorageSupport:
    """
    Shared node capability, agent availability, and artifact store guards for storage coordinators.
    """

    def __init__(
        self,
        nodes: NodeRepository,
        agents: StorageAgentPort | None,
        store: ImageStore | None,
    ) -> None:
        """
        Initialise storage guard helpers.

        :param nodes: node repository.
        :param agents: optional mTLS agent port.
        :param store: optional backend artifact store.
        """
        self._nodes = nodes
        self.agents = agents
        self.store = store

    async def require_storage_node(self, node_id: UUID) -> Node:
        """
        Verify ``node_id`` exists, is active and advertises ``CAPABILITY_STORAGE_ADMIN``.

        :param node_id: host node UUID.
        """
        node = await self._nodes.get(node_id)
        if node is None:
            raise NodeNotFoundError(str(node_id))

        if node.revoked or CAPABILITY_STORAGE_ADMIN not in node.capabilities:
            raise NodeUnavailableError(f"node {node.name} does not advertise {CAPABILITY_STORAGE_ADMIN}")

        return node

    def require_agents(self) -> StorageAgentPort:
        """
        Return the configured agent client or raise 503 if unavailable.

        :return: The configured agent client or raise 503 if unavailable.
        """
        if self.agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        return self.agents

    def require_store(self) -> ImageStore:
        """
        Return the backend ``ImageStore`` or raise 503 if storage is unconfigured.

        :return: The backend ``ImageStore`` or raise 503 if storage is unconfigured.
        """
        if self.store is None:
            raise ImageStorageMissingError("image storage is not configured")

        return self.store
