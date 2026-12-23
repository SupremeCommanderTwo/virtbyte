"""
Test support for the compute slice: a loopback agent and a prepared node.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from harness import LocalBackend
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport

from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, DEFAULT_PROJECT_ID, Node
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.commands import CommandRequest, CommandResponse
from virtbyte_contracts.observation import NodeObservation

HOST = {
    "hostname": "kvm1",
    "os": "Linux",
    "kernel": "6",
    "architecture": "x86_64",
    "cpu_model": "cpu",
    "logical_cpus": 8,
    "memory_total_bytes": 100,
    "memory_available_bytes": 50,
    "uptime_seconds": 1,
    "kvm_present": True,
    "kvm_accessible": True,
    "filesystems": [],
    "interfaces": [],
}
DEFINITION = (
    "<domain type='kvm'><name>{name}</name><memory unit='MiB'>512</memory>"
    "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
)
MIB = 1 << 20
PROJECT = DEFAULT_PROJECT_ID
type Scripted = Callable[[CommandRequest], Awaitable[CommandResponse]]


class LoopbackAgents:
    """
    The backend's view of an agent: the real executor, in process.

    ``scripted`` answers replace the executor for chosen calls, so tests can make
    the agent lie, fail or stay silent.
    """

    def __init__(self, executor: CommandExecutor) -> None:
        self.executor = executor
        self.calls: list[CommandRequest] = []
        self.scripted: list[Scripted | AgentError] = []
        self.images: list[str] = []

    async def ensure_image(self, address: AgentAddress, *, sha256: str, source: Path, size: int) -> None:
        self.images.append(sha256)

    async def command(self, endpoint: str, *, pin: bytes, request: CommandRequest) -> CommandResponse:
        self.calls.append(request)
        if self.scripted:
            step = self.scripted.pop(0)
            if isinstance(step, AgentError):
                raise step
            return await step(request)
        return await self.executor.execute(request)


@dataclass
class World:
    """
    One node with one libvirt guest, an agent for it and an engine.
    """

    local: LocalBackend
    node_id: UUID
    guest: UUID
    libvirt: AsyncLibvirtClient
    agents: LoopbackAgents
    engine: TaskEngine
    journal: CommandJournal
    domains: list[UUID] = field(default_factory=list)

    async def report(self, *, capabilities: bool = True) -> None:
        """
        Make the node report the libvirt domains it currently has.
        """
        domains = await self.libvirt.list_domains()
        vms = [
            {
                "uuid": str(domain.uuid),
                "name": domain.name,
                "state": ("running" if await self.libvirt.get_domain_state(domain) == 1 else "stopped"),
                "vcpus": 2,
                "memory_bytes": 512 * MIB,
            }
            for domain in domains
        ]
        observation = NodeObservation.model_validate(
            {
                "collected_at_unix_ms": int(time.time() * 1000),
                "capabilities": ["vm-actions-v1"] if capabilities else [],
                "host": HOST,
                "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": vms},
            }
        )
        await self.local.services.nodes.record_observation(self.node_id, observation)

    async def define(self, name: str) -> UUID:
        """
        Define one more guest and report it.

        :param name: the guest's name.
        """
        domain = await self.libvirt.define_domain(DEFINITION.format(name=name))
        await self.report()
        return UUID(str(domain.uuid))


async def build_world(local: LocalBackend, tmp_path: Path) -> World:
    """
    Create a ready node, a defined guest and an engine over a loopback agent.

    :param local: the running backend.
    :param tmp_path: where the agent's journal lives.
    """
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID, name="kvm1", endpoint="https://127.0.0.1:8443", certificate_sha256=b"k" * 32
    )
    async with local.services.database.transaction() as session:
        session.add(node)

    libvirt = AsyncLibvirtClient(AsyncFakeTransport())
    domain = await libvirt.define_domain(DEFINITION.format(name="web"))
    journal = CommandJournal(tmp_path / "operations")
    executor = CommandExecutor(libvirt, journal, CommandPolicy(node.id, shutdown_wait=0.05, poll=0.01))
    agents = LoopbackAgents(executor)
    engine = TaskEngine(
        local.services.database, agents, TaskEngineOptions(local.clock, interval=1, concurrency=4, jitter=lambda: 1.0)
    )
    world = World(local, node.id, UUID(str(domain.uuid)), libvirt, agents, engine, journal)
    await world.report()
    return world


def adopt_body(world: World, guest: UUID | None = None) -> dict[str, str]:
    """
    The adoption request for a guest of the world.

    :param world: the prepared node.
    :param guest: the guest; the world's first one by default.
    """
    return {"node_id": str(world.node_id), "libvirt_uuid": str(guest or world.guest)}


def key() -> dict[str, str]:
    """
    A fresh ``Idempotency-Key`` header.
    """
    return {"Idempotency-Key": str(uuid4())}
