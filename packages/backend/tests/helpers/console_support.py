"""
Test support for consoles: a real chain from browser to a fake VNC server.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import uvicorn
from compute_support import HOST
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from harness import LocalBackend
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from tls_servers import serving

from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, DEFAULT_PROJECT_ID, ManagedVm, Node
from virtbyte_contracts.commands import CommandKind, CommandRequest
from virtbyte_contracts.observation import NodeObservation

CAPABILITIES = ["vm-actions-v1", "vm-console-vnc-v1"]
BASE = f"/api/v1/projects/{DEFAULT_PROJECT_ID}"


class VncServer:
    """
    A stand-in VNC server: it greets, then echoes what it is sent.
    """

    def __init__(self) -> None:
        self.received = bytearray()
        self.port = 0
        self._server: asyncio.Server | None = None
        self._clients: list[asyncio.StreamWriter] = []

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def drop_clients(self) -> None:
        """
        Close every open connection, as a guest that powers off would.
        """
        for writer in self._clients:
            writer.close()

    async def stop(self) -> None:
        assert self._server is not None
        self.drop_clients()
        self._server.close()
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients.append(writer)
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        while chunk := await reader.read(65536):
            self.received.extend(chunk)
            writer.write(chunk)
            await writer.drain()
        writer.close()


@dataclass
class Rig:
    """
    The whole chain: backend, mTLS agent, fake libvirt, fake VNC server.
    """

    local: LocalBackend
    backend_url: str
    agent_url: str
    vnc: VncServer
    libvirt: AsyncLibvirtClient
    vm_id: UUID
    guest: UUID
    node_id: UUID

    @property
    def stream_base(self) -> str:
        """
        The WebSocket base URL of the backend.
        """
        return self.backend_url.replace("http://", "ws://")

    async def report(self, *, state: str = "running", capabilities: list[str] | None = None) -> None:
        """
        Report the node and its one guest to the backend.
        """
        observation = NodeObservation.model_validate(
            {
                "collected_at_unix_ms": 1_700_000_000_000,
                "capabilities": CAPABILITIES if capabilities is None else capabilities,
                "host": HOST,
                "hypervisor": {
                    "driver": "QEMU",
                    "libvirt_version": 1,
                    "hypervisor_version": 1,
                    "vms": [
                        {"uuid": str(self.guest), "name": "g", "state": state, "vcpus": 1, "memory_bytes": 1 << 26}
                    ],
                },
            }
        )
        await self.local.services.nodes.record_observation(self.node_id, observation)


@asynccontextmanager
async def rig(local: LocalBackend, pki: Path, tmp_path: Path) -> AsyncIterator[Rig]:
    """
    Build and serve the chain, bound and running, with the console capability.

    :param local: the running local-mode backend with polling certificates.
    :param pki: the development PKI.
    :param tmp_path: where the agent's journal lives.
    """
    vnc = VncServer()
    await vnc.start()
    guest, vm_id, node_id = uuid4(), uuid4(), uuid4()
    libvirt = AsyncLibvirtClient(AsyncFakeTransport())
    await libvirt.define_domain(
        f"<domain type='kvm'><name>g</name><uuid>{guest}</uuid>"
        "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
        f"<devices><graphics type='vnc' port='{vnc.port}' autoport='no' "
        "listen='127.0.0.1'/></devices></domain>"
    )
    await libvirt.start_domain(guest)
    journal = CommandJournal(tmp_path / "operations")
    journal.begin(
        CommandRequest(
            command_id=uuid4(),
            kind=CommandKind.CLAIM,
            node_id=node_id,
            project_id=DEFAULT_PROJECT_ID,
            vm_id=vm_id,
            libvirt_uuid=guest,
            generation=1,
            deadline_unix_ms=2_000_000_000_000,
        )
    )

    async def open_connection() -> AsyncLibvirtClient:
        return libvirt

    agent = create_app(
        open_connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(client, journal, CommandPolicy(node_id)),
            console_factory=lambda client, executor: ConsoleRelay(client, executor.journal, node_id),
        ),
    )
    certificate = x509.load_pem_x509_certificate((pki / "agent.crt").read_bytes())
    pin = certificate.fingerprint(hashes.SHA256())
    async with (
        serving(agent, certificate=pki / "agent.crt", key=pki / "agent.key", client_ca=pki / "ca.crt") as agent_url,
        serving_plain(local) as backend_url,
    ):
        async with local.services.database.transaction() as session:
            session.add(
                Node(id=node_id, cluster_id=DEFAULT_CLUSTER_ID, name="kvm", endpoint=agent_url, certificate_sha256=pin)
            )
        async with local.services.database.transaction() as session:
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=DEFAULT_PROJECT_ID,
                    node_id=node_id,
                    libvirt_uuid=guest,
                    name="g",
                    vcpus=1,
                    memory_bytes=1 << 26,
                    adopted=True,
                    origin="provisioned",
                )
            )
        built = Rig(local, backend_url, agent_url, vnc, libvirt, vm_id, guest, node_id)
        await built.report()
        try:
            yield built
        finally:
            await local.services.agents.aclose()
            journal.close()
            await vnc.stop()


@asynccontextmanager
async def serving_plain(local: LocalBackend) -> AsyncIterator[str]:
    """
    Serve the already started backend over plain HTTP on loopback.

    :param local: the running backend, whose lifespan is already entered.
    """
    server = uvicorn.Server(
        uvicorn.Config(
            local.app, host="127.0.0.1", port=0, log_level="warning", lifespan="off", timeout_graceful_shutdown=1
        )
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def browser_cookies(local: LocalBackend, grant_headers: dict[str, str]) -> str:
    """
    Build the ``Cookie`` header a browser would send to the stream.

    :param local: the backend, whose operator cookie the browser holds.
    :param grant_headers: the grant response's headers, with the ticket cookie.
    """
    jar = {cookie.name: cookie.value for cookie in local.browser.cookies.jar}
    operator = jar.get("virtbyte_operator", "")
    ticket = grant_headers.get("set-cookie", "").split(";", 1)[0]
    return f"virtbyte_operator={operator}; {ticket}"
