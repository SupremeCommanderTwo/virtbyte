"""
Test support for provisioning: sites that behave like approved, fresh hosts.
"""

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from compute_support import HOST
from harness import LocalBackend
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.xml.capabilities import Capabilities
from sqlalchemy import select

from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, Network, Node, StoragePool
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.commands import CommandRequest, CommandResponse
from virtbyte_contracts.observation import NodeObservation

GIB = 1 << 30
PROJECT = "01900000-0000-7000-8000-000000000002"
BASE = f"/api/v1/projects/{PROJECT}"
CAPABILITIES = [
    "vm-actions-v1",
    "vm-reboot-v1",
    "vm-provision-v1",
    "vm-image-v1",
    "vm-cloud-init-v1",
    "vm-force-stop-v1",
    "vm-configure-v1",
    "vm-hardware-v1",
    "vm-retained-disks-v1",
    "vm-delete-v1",
    "vm-retained-cleanup-v1",
    "vm-snapshot-v1",
]
KVM = (
    "<capabilities><host><uuid>6f5b1d76-0a7e-4a3c-9d38-1a6a3e9d2a11</uuid>"
    "<cpu><arch>x86_64</arch></cpu></host><guest><os_type>hvm</os_type>"
    "<arch name='x86_64'><wordsize>64</wordsize><domain type='qemu'/>"
    "<domain type='kvm'/></arch></guest></capabilities>"
)

type Json = dict[str, Any]


class Hypervisor(AsyncLibvirtClient):
    """
    The fake daemon, taught the queries it lacks, recording uploads.
    """

    def __init__(self) -> None:
        super().__init__(AsyncFakeTransport())
        self.uploaded: list[bytes] = []

    async def is_pool_active(self, pool: object) -> bool:
        return True

    async def is_network_active(self, network: object) -> bool:
        return True

    async def get_capabilities(self) -> Capabilities:
        return Capabilities.from_xml(KVM)

    async def get_pool_volume_path(self, pool: object, volume: object) -> str:
        return f"/pool/{volume}"

    async def upload_pool_volume(
        self, pool: object, volume: object, offset: int = 0, length: int = 0, *, flags: int = 0
    ) -> Any:
        return Upload(self)

    async def resize_pool_volume(  # type: ignore[override]
        self, pool: object, volume: object, capacity: int, *args: object, **kwargs: object
    ) -> None:
        return None


class Upload:
    """
    A stand-in for a libvirt upload stream.
    """

    def __init__(self, host: Hypervisor) -> None:
        self.host = host
        self.data = b""

    async def write(self, data: bytes) -> int:
        self.data += data
        return len(data)

    async def close(self) -> None:
        self.host.uploaded.append(self.data)


@dataclass
class Site:
    """
    One node: its fake hypervisor, its agent and its database identity.
    """

    local: LocalBackend
    name: str
    endpoint: str
    node_id: UUID
    hypervisor: Hypervisor
    executor: CommandExecutor
    pool_uuid: UUID
    network_uuid: UUID
    cpus: int
    memory: int
    pool_free: int
    pool_id: UUID = field(default_factory=uuid4)
    network_id: UUID = field(default_factory=uuid4)

    def observation(
        self, *, kvm: bool = True, capabilities: list[str] | None = None, vms: list[Json] | None = None
    ) -> NodeObservation:
        """
        Describe the node as its agent would report it.
        """
        return NodeObservation.model_validate(
            {
                "collected_at_unix_ms": int(time.time() * 1000),
                "capabilities": CAPABILITIES if capabilities is None else capabilities,
                "host": HOST
                | {"logical_cpus": self.cpus, "memory_total_bytes": self.memory, "memory_available_bytes": self.memory},
                "hypervisor": {
                    "kvm_supported": kvm,
                    "driver": "QEMU",
                    "libvirt_version": 1,
                    "hypervisor_version": 1,
                    "vms": vms or [],
                    "storage_pools": [
                        {
                            "uuid": str(self.pool_uuid),
                            "name": "images",
                            "type": "dir",
                            "state": "running",
                            "capacity_bytes": self.pool_free,
                            "allocation_bytes": 0,
                            "available_bytes": self.pool_free,
                        }
                    ],
                    "networks": [{"uuid": str(self.network_uuid), "name": "lan", "active": True}],
                },
            }
        )

    async def report(self, **options: Any) -> None:
        """
        Report the node to the backend, refreshing its freshness.

        Unless told which guests exist, it reports the hypervisor's own domains.

        :param options: ``kvm``, ``capabilities`` or an explicit ``vms`` list.
        """
        if "vms" not in options:
            options["vms"] = await self.domains()
        await self.local.services.nodes.record_observation(self.node_id, self.observation(**options))

    async def volumes_left(self) -> list[str]:
        """
        Name the volumes still in this site's pool.
        """
        volumes = await self.hypervisor.list_pool_volumes(self.pool_uuid)
        return sorted(v.name for v in volumes)

    async def domains(self) -> list[Json]:
        """
        Describe the hypervisor's domains the way the agent's scan would.
        """
        described: list[Json] = []
        for domain in await self.hypervisor.list_domains():
            state = await self.hypervisor.get_domain_state(domain)
            described.append(
                {
                    "uuid": str(domain.uuid),
                    "name": domain.name,
                    "state": "running" if state == 1 else "stopped",
                    "vcpus": domain.vcpu.value if domain.vcpu else 1,
                    "memory_bytes": (domain.memory.value if domain.memory else 1) << 20,
                }
            )
        return described

    async def ids(self) -> None:
        """
        Load the backend's ids of this site's pool and network.
        """
        async with self.local.services.database.transaction() as session:
            self.pool_id = (
                await session.scalars(select(StoragePool.id).where(StoragePool.node_id == self.node_id))
            ).one()
            self.network_id = (await session.scalars(select(Network.id).where(Network.node_id == self.node_id))).one()


class SeedRecorder:
    """
    Builds stand-in seed media and remembers what it was asked to build.
    """

    def __init__(self) -> None:
        self.built: list[tuple[UUID, Any]] = []

    async def build(self, vm_id: UUID, spec: Any) -> bytes:
        self.built.append((vm_id, spec))
        return f"ISO:{vm_id}".encode()


class Fleet:
    """
    The agents of several sites, as the engine's command sender.
    """

    def __init__(self) -> None:
        self.sites: dict[str, Site] = {}
        self.calls: list[CommandRequest] = []
        self.scripted: list[CommandResponse | AgentError] = []
        self.sent_images: list[str] = []
        self.seeds = SeedRecorder()

    async def ensure_image(self, address: AgentAddress, *, sha256: str, source: Path, size: int) -> None:
        self.sent_images.append(sha256)
        provisioner = self.sites[address.endpoint].executor.provisioner
        assert provisioner is not None
        if provisioner.cache.verified_size(sha256) is not None:
            return

        data = await asyncio.to_thread(source.read_bytes)

        async def body() -> Any:
            yield data

        await provisioner.cache.store(sha256, size, body())

    async def command(self, endpoint: str, *, pin: bytes, request: CommandRequest) -> CommandResponse:
        self.calls.append(request)
        if self.scripted:
            step = self.scripted.pop(0)
            if isinstance(step, AgentError):
                raise step
            return step
        return await self.sites[endpoint].executor.execute(request)


@dataclass
class Cloud:
    """
    A backend, its sites and an engine wired to them.
    """

    local: LocalBackend
    fleet: Fleet
    engine: TaskEngine
    sites: list[Site]

    async def run(self) -> None:
        """
        Deliver every due task.
        """
        await self.engine.run_once()

    def close(self) -> None:
        """
        Close every agent's journal.
        """
        for site in self.sites:
            site.executor.close()


async def build_cloud(
    local: LocalBackend,
    tmp_path: Path,
    *,
    sites: int = 1,
    cpus: int = 8,
    memory: int = 16 * GIB,
    pool_free: int = 100 * GIB,
) -> Cloud:
    """
    Create fresh, approved, reporting sites and an engine over their agents.

    :param local: the running backend.
    :param tmp_path: where the agents keep their state.
    :param sites: how many nodes.
    :param cpus: logical CPUs per node.
    :param memory: memory per node.
    :param pool_free: free bytes of each node's pool.
    """
    fleet = Fleet()
    seeds = SeedRecorder()
    fleet.seeds = seeds
    built: list[Site] = []
    for number in range(1, sites + 1):
        node = Node(
            cluster_id=DEFAULT_CLUSTER_ID,
            name=f"kvm{number}",
            endpoint=f"https://10.0.0.{number}:8443",
            certificate_sha256=bytes([number]) * 32,
        )
        async with local.services.database.transaction() as session:
            session.add(node)

        hypervisor = Hypervisor()
        pool = await hypervisor.define_pool(
            "<pool type='dir'><name>images</name><target><path>/pool</path></target></pool>"
        )
        network = await hypervisor.define_network("<network><name>lan</name></network>")
        await hypervisor.start_pool(pool)
        await hypervisor.start_network(network)
        pool_uuid, network_uuid = UUID(str(pool.uuid)), UUID(str(network.uuid))
        provisioner = Provisioner(
            hypervisor,
            ProvisioningPolicy(frozenset({pool_uuid}), frozenset({network_uuid})),
            ProvisioningArtifacts(ImageCache(tmp_path / f"site{number}" / "images"), seed_builder=seeds.build),
        )
        executor = CommandExecutor(
            hypervisor,
            CommandJournal(tmp_path / f"site{number}" / "operations"),
            CommandPolicy(node.id, shutdown_wait=0.05, poll=0.01, allow_force_stop=True),
            GuestHandlers(
                provisioner=provisioner,
                lifecycle=Lifecycle(
                    hypervisor,
                    LifecyclePolicy(
                        frozenset({pool_uuid}),
                        LifecyclePermissions(allow_delete=True, allow_cleanup=True, allow_snapshots=True),
                    ),
                ),
            ),
        )
        site = Site(
            local,
            node.name,
            node.endpoint,
            node.id,
            hypervisor,
            executor,
            pool_uuid,
            network_uuid,
            cpus,
            memory,
            pool_free,
        )
        fleet.sites[node.endpoint] = site
        await site.report()
        await site.ids()
        built.append(site)

    engine = TaskEngine(
        local.services.database,
        fleet,
        TaskEngineOptions(local.clock, interval=1, concurrency=4, jitter=lambda: 1.0),
        store=local.services.images.store,
    )
    return Cloud(local, fleet, engine, built)


def request_body(site: Site, **changes: object) -> Json:
    """
    A valid provisioning request for a site.

    :param site: the node to provision on.
    :param changes: fields to override.
    """
    return {
        "name": "web-01",
        "vcpus": 2,
        "memory_mib": 1024,
        "disk_gib": 8,
        "storage_pool_id": str(site.pool_id),
        "network_id": str(site.network_id),
    } | changes


def key() -> dict[str, str]:
    """
    A fresh ``Idempotency-Key`` header.
    """
    return {"Idempotency-Key": str(uuid4())}
