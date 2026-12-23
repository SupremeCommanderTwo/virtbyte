"""
The agent's console relay, over a real WebSocket to a fake VNC server.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services import console as console_module
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_contracts.commands import CommandKind, CommandRequest
from virtbyte_contracts.console import ConsoleGrant

NODE, PROJECT, VM, GUEST = uuid4(), uuid4(), uuid4(), uuid4()


class VncServer:
    """
    A stand-in VNC server: it greets, then echoes what it is sent.
    """

    def __init__(self) -> None:
        self.received = bytearray()
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        while chunk := await reader.read(65536):
            self.received.extend(chunk)
            writer.write(chunk)
            await writer.drain()
        writer.close()


class Host:
    """
    An agent serving its console over a real socket, with one bound guest.
    """

    def __init__(self, tmp_path: Path, vnc: VncServer) -> None:
        self.vnc = vnc
        self.libvirt = AsyncLibvirtClient(AsyncFakeTransport())
        self.journal = CommandJournal(tmp_path / "operations")
        self.url = ""

    async def define(self, graphics: str | None = None, *, start: bool = True) -> None:
        display = (
            graphics
            if graphics is not None
            else (f"<graphics type='vnc' port='{self.vnc.port}' autoport='no' listen='127.0.0.1'/>")
        )
        await self.libvirt.define_domain(
            f"<domain type='kvm'><name>g</name><uuid>{GUEST}</uuid>"
            "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
            f"<devices>{display}</devices></domain>"
        )
        if start:
            await self.libvirt.start_domain(GUEST)

    def bind(self, **changes: object) -> None:
        fields: dict[str, object] = {
            "command_id": uuid4(),
            "kind": CommandKind.CLAIM,
            "node_id": NODE,
            "project_id": PROJECT,
            "vm_id": VM,
            "libvirt_uuid": GUEST,
            "generation": 1,
            "deadline_unix_ms": 2_000_000_000_000,
        }
        self.journal.begin(CommandRequest(**(fields | changes)))


def grant(**changes: object) -> str:
    fields: dict[str, object] = {
        "session_id": uuid4(),
        "node_id": NODE,
        "project_id": PROJECT,
        "vm_id": VM,
        "libvirt_uuid": GUEST,
        "generation": 1,
        "expires_unix_ms": int((time.time() + 60) * 1000),
    }
    return ConsoleGrant(**(fields | changes)).model_dump_json()


@asynccontextmanager
async def serving(tmp_path: Path) -> AsyncIterator[tuple[Host, VncServer]]:
    vnc = VncServer()
    await vnc.start()
    host = Host(tmp_path, vnc)

    async def open_connection() -> AsyncLibvirtClient:
        return host.libvirt

    app = create_app(
        open_connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(client, host.journal, CommandPolicy(NODE)),
            console_factory=lambda client, executor: ConsoleRelay(client, executor.journal, NODE),
        ),
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", ws="websockets-sansio"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    host.url = f"ws://127.0.0.1:{port}/v1/console"
    try:
        yield host, vnc
    finally:
        server.should_exit = True
        await task
        await vnc.stop()
        host.journal.close()


async def ask(host: Host, text: str) -> tuple[ClientConnection, dict[str, object]]:
    connection = await connect(host.url, max_size=1 << 20)
    await connection.send(text)
    answer = json.loads(await connection.recv())
    return connection, answer


async def test_a_granted_console_relays_bytes_both_ways_untouched(tmp_path: Path) -> None:
    async with serving(tmp_path) as (host, vnc):
        await host.define()
        host.bind()

        connection, answer = await ask(host, grant())
        banner = await connection.recv()
        await connection.send(b"\x01\x02keys")
        echoed = await connection.recv()
        await connection.close()
        await asyncio.sleep(0.1)

    assert answer == {"ok": True, "error": None}
    assert banner == b"RFB 003.008\n"
    assert echoed == b"\x01\x02keys" and bytes(vnc.received) == b"\x01\x02keys"


@pytest.mark.parametrize(
    ("setup", "change", "reason"),
    [
        ("unbound", {}, "not bound"),
        ("bound", {"node_id": uuid4()}, "another node"),
        ("bound", {"expires_unix_ms": 1}, "expired"),
        ("bound", {"project_id": uuid4()}, "different guest or project"),
        ("bound", {"libvirt_uuid": uuid4()}, "different guest or project"),
    ],
)
async def test_a_grant_for_something_not_bound_here_is_refused(
    tmp_path: Path, setup: str, change: dict[str, object], reason: str
) -> None:
    async with serving(tmp_path) as (host, _):
        await host.define()
        if setup == "bound":
            host.bind()

        connection, answer = await ask(host, grant(**change))
        with pytest.raises(ConnectionClosed):
            await connection.recv()

    assert answer["ok"] is False and reason in str(answer["error"])


async def test_an_older_generation_and_a_deleted_vm_are_refused(tmp_path: Path) -> None:
    async with serving(tmp_path) as (host, _):
        await host.define()
        host.bind(generation=5)
        _, stale = await ask(host, grant(generation=4))
        host.journal.mark_deleted(VM)
        _, deleted = await ask(host, grant(generation=9))

    assert "older" in str(stale["error"])
    assert "not bound" in str(deleted["error"])


@pytest.mark.parametrize(
    ("display", "start", "reason"),
    [
        (None, False, "stopped"),
        ("", True, "no VNC display"),
        ("<graphics type='vnc' port='5900' listen='0.0.0.0'/>", True, "not a local port"),
        ("<graphics type='vnc' port='-1' autoport='yes'/>", True, "not a local port"),
        ("<graphics type='vnc' port='1' listen='127.0.0.1'/>", True, "not reachable"),
    ],
)
async def test_a_guest_without_a_usable_local_vnc_display_is_refused(
    tmp_path: Path, display: str | None, start: bool, reason: str
) -> None:
    async with serving(tmp_path) as (host, _):
        await host.define(display, start=start)
        host.bind()

        _, answer = await ask(host, grant())

    assert answer["ok"] is False and reason in str(answer["error"])


async def test_garbage_and_silence_are_not_grants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console_module, "GRANT_WAIT_SECONDS", 0.2)
    async with serving(tmp_path) as (host, _):
        junk, junk_answer = await ask(host, '{"nope": 1}')
        silent = await connect(host.url)
        silent_answer = json.loads(await silent.recv())
        await junk.close()

    assert junk_answer["ok"] is False and silent_answer["ok"] is False


async def test_sessions_are_bounded_per_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console_module, "MAX_SESSIONS", 1)
    async with serving(tmp_path) as (host, _):
        await host.define()
        host.bind()
        first, answer = await ask(host, grant())
        second = await connect(host.url)
        refused = json.loads(await second.recv())
        await first.close()

    assert answer["ok"] is True
    assert refused["ok"] is False and "too many" in refused["error"]


async def test_an_oversized_frame_ends_the_session(tmp_path: Path) -> None:
    async with serving(tmp_path) as (host, vnc):
        await host.define()
        host.bind()
        connection, _ = await ask(host, grant())
        await connection.recv()

        await connection.send(b"x" * (64 * 1024 + 1))
        with pytest.raises(ConnectionClosed):
            for _ in range(5):
                await asyncio.wait_for(connection.recv(), 2)

    assert bytes(vnc.received) == b""


async def test_the_session_ends_when_the_grant_does(tmp_path: Path) -> None:
    async with serving(tmp_path) as (host, _):
        await host.define()
        host.bind()
        soon = int((time.time() + 0.4) * 1000)
        connection, answer = await ask(host, grant(expires_unix_ms=soon))
        await connection.recv()

        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(connection.recv(), 3)

    assert answer["ok"] is True


async def test_the_capability_is_advertised_when_a_relay_exists(tmp_path: Path) -> None:
    async with serving(tmp_path) as (host, _):
        url = host.url.replace("ws://", "http://").removesuffix("/v1/console")
        async with httpx.AsyncClient() as http:
            observation = (await http.get(f"{url}/v1/observation")).json()

    assert "vm-console-vnc-v1" in observation["capabilities"]


async def test_serial_console_and_fd_graphics_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from libvirtpy.errors import LibvirtPyError
    from libvirtpy.rpc.errors import NotSupportedError

    async with serving(tmp_path) as (host, _):
        await host.define()
        host.bind()

        class _FakeStream:
            def __init__(self) -> None:
                self.written = bytearray()
                self._sent_banner = False
                self._got_input = asyncio.Event()
                self.closed = False

            async def read(self, _n: int) -> bytes:
                if not self._sent_banner:
                    self._sent_banner = True
                    return b"serial-out"
                await self._got_input.wait()
                return b""

            async def write(self, data: bytes) -> None:
                self.written.extend(data)
                self._got_input.set()

            async def close(self) -> None:
                self.closed = True
                self._got_input.set()

        stream = _FakeStream()
        monkeypatch.setattr(host.libvirt, "open_domain_console", AsyncMock(return_value=stream))
        conn, ans = await ask(host, grant(protocol="serial"))
        assert ans == {"ok": True, "error": None}
        await conn.send("ls\n")
        assert await conn.recv() == b"serial-out"
        await conn.close()
        await asyncio.sleep(0.05)
        assert stream.closed and bytes(stream.written) == b"ls\n"

        # Serial open error refused cleanly
        monkeypatch.setattr(host.libvirt, "open_domain_console", AsyncMock(side_effect=LibvirtPyError("no pty")))
        _, err_ans = await ask(host, grant(protocol="serial"))
        assert err_ans["ok"] is False and "serial console unavailable" in str(err_ans["error"])

    # FD passing fallback when open_domain_graphics_fd raises NotSupportedError
    vnc = VncServer()
    await vnc.start()
    host2 = Host(tmp_path / "fd", vnc)
    try:
        await host2.define()
        host2.bind()
        relay = ConsoleRelay(
            host2.libvirt,
            host2.journal,
            NODE,
            options=console_module.ConsoleOptions(prefer_libvirt_fd=True),
        )
        target = await relay._endpoint_target(ConsoleGrant.model_validate_json(grant()))
        assert isinstance(target, console_module._LibvirtFdTarget)
        monkeypatch.setattr(host2.libvirt, "open_domain_graphics_fd", AsyncMock(side_effect=NotSupportedError("no fd")))
        reader, writer = await relay._connect_display(GUEST, target)
        assert await reader.read(16) == b"RFB 003.008\n"
        writer.close()
        await writer.wait_closed()
    finally:
        await vnc.stop()
        host2.journal.close()
