"""
Slice 16 console isolation: ``SCM_RIGHTS`` FD passing, UNIX sockets, and FD-broker relay.
"""

import asyncio
import json
import socket
import tempfile
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import uvicorn
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.rpc.errors import ErrorNumber, NotSupportedError
from websockets.asyncio.client import connect

from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.security.fdpass import FdTransferError, recv_fd, send_fd
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.console import ConsoleOptions, ConsoleRelay
from virtbyte_contracts.commands import CommandKind, CommandRequest
from virtbyte_contracts.console import ConsoleGrant

NODE, PROJECT, VM, GUEST = uuid4(), uuid4(), uuid4(), uuid4()


def test_send_and_recv_fd_round_trips_a_socket_pair() -> None:
    tx, rx = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    app_left, app_right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        send_fd(tx, app_right.fileno())
        app_right.close()
        received = recv_fd(rx)
        try:
            app_left.sendall(b"RFB 003.008\n")
            received.setblocking(True)
            assert received.recv(64) == b"RFB 003.008\n"
        finally:
            received.close()
    finally:
        tx.close()
        rx.close()
        app_left.close()


def test_recv_fd_rejects_empty_ancillary_message() -> None:
    import pytest

    tx, rx = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        tx.sendall(b"hello")
        with pytest.raises(FdTransferError, match="no file descriptor"):
            recv_fd(rx)
    finally:
        tx.close()
        rx.close()


@asynccontextmanager
async def _serve_relay(
    tmp_path: Path,
    *,
    fd_broker_dir: Path | None,
    prefer_libvirt_fd: bool = False,
    fake: FakeLibvirt | None = None,
) -> AsyncIterator[tuple[str, AsyncLibvirtClient, CommandJournal]]:
    daemon = fake or FakeLibvirt()
    libvirt = AsyncLibvirtClient(AsyncFakeTransport(daemon))
    journal = CommandJournal(tmp_path / "operations")

    async def open_connection() -> AsyncLibvirtClient:
        return libvirt

    app = create_app(
        open_connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(client, journal, CommandPolicy(NODE)),
            console_factory=lambda client, executor: ConsoleRelay(
                client,
                executor.journal,
                NODE,
                options=ConsoleOptions(fd_broker_dir=fd_broker_dir, prefer_libvirt_fd=prefer_libvirt_fd),
            ),
        ),
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", ws="websockets-sansio"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)

    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"ws://127.0.0.1:{port}/v1/console", libvirt, journal
    finally:
        server.should_exit = True
        await task
        journal.close()
        await libvirt.close()
        daemon.close()


def _bind_and_grant(journal: CommandJournal) -> str:
    journal.begin(
        CommandRequest(
            command_id=uuid4(),
            kind=CommandKind.CLAIM,
            node_id=NODE,
            project_id=PROJECT,
            vm_id=VM,
            libvirt_uuid=GUEST,
            generation=1,
            deadline_unix_ms=2_000_000_000_000,
        )
    )
    return ConsoleGrant(
        session_id=uuid4(),
        node_id=NODE,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=GUEST,
        generation=1,
        expires_unix_ms=int((time.time() + 60) * 1000),
    ).model_dump_json()


async def _serve_unix_vnc(path: Path, received: bytearray) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        while chunk := await reader.read(4096):
            received.extend(chunk)
            writer.write(chunk)
            await writer.drain()
        writer.close()

    return await asyncio.start_unix_server(handle, path=str(path))


async def test_console_relay_connects_over_libvirt_unix_socket(tmp_path: Path) -> None:
    vnc_sock = tmp_path / "vnc.sock"
    received = bytearray()
    vnc_server = await _serve_unix_vnc(vnc_sock, received)

    try:
        async with _serve_relay(tmp_path, fd_broker_dir=None) as (ws_url, libvirt, journal):
            await libvirt.define_domain(
                f"<domain type='kvm'><name>u</name><uuid>{GUEST}</uuid>"
                "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
                f"<devices><graphics type='vnc' socket='{vnc_sock}'/></devices></domain>"
            )
            await libvirt.start_domain(GUEST)
            grant = _bind_and_grant(journal)

            ws = await connect(ws_url, max_size=1 << 20)
            await ws.send(grant)
            answer = json.loads(await ws.recv())
            banner = await ws.recv()
            await ws.send(b"\x01unix")
            echoed = await ws.recv()
            await ws.close()

        assert answer == {"ok": True, "error": None}
        assert banner == b"RFB 003.008\n"
        assert echoed == b"\x01unix" and bytes(received) == b"\x01unix"
    finally:
        vnc_server.close()
        await vnc_server.wait_closed()


async def test_console_relay_accepts_scm_rights_fd_from_broker_socket(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="vb-") as short_root:
        short = Path(short_root)
        broker_sock = short / f"{GUEST}.sock"
        vnc_sock = short / "vnc.sock"
        received = bytearray()
        vnc_server = await _serve_unix_vnc(vnc_sock, received)

        stop_event = threading.Event()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(broker_sock))
        listener.listen(2)
        listener.settimeout(0.05)

        def _broker_loop() -> None:
            while not stop_event.is_set():
                try:
                    conn, _ = listener.accept()
                except TimeoutError:
                    continue
                with conn, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
                    upstream.connect(str(vnc_sock))
                    send_fd(conn, upstream.fileno())

        thread = threading.Thread(target=_broker_loop, daemon=True)
        thread.start()

        try:
            async with _serve_relay(tmp_path, fd_broker_dir=short) as (ws_url, libvirt, journal):
                await libvirt.define_domain(
                    f"<domain type='kvm'><name>b</name><uuid>{GUEST}</uuid>"
                    "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
                    "<devices><graphics type='vnc' port='5900' autoport='no' listen='127.0.0.1'/></devices></domain>"
                )
                await libvirt.start_domain(GUEST)
                grant = _bind_and_grant(journal)

                ws = await connect(ws_url, max_size=1 << 20)
                await ws.send(grant)
                answer = json.loads(await ws.recv())
                banner = await ws.recv()
                await ws.send(b"\x02broker")
                echoed = await ws.recv()
                await ws.close()

            assert answer == {"ok": True, "error": None}
            assert banner == b"RFB 003.008\n"
            assert echoed == b"\x02broker" and bytes(received) == b"\x02broker"
        finally:
            stop_event.set()
            thread.join(timeout=2)
            listener.close()
            vnc_server.close()
            await vnc_server.wait_closed()


async def test_console_relay_opens_headless_display_via_libvirt_graphics_fd(tmp_path: Path) -> None:
    fake = FakeLibvirt()
    async with _serve_relay(tmp_path, fd_broker_dir=None, fake=fake) as (ws_url, libvirt, journal):
        await libvirt.define_domain(
            f"<domain type='kvm'><name>headless</name><uuid>{GUEST}</uuid>"
            "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
            "<devices><graphics type='vnc'><listen type='none'/></graphics></devices></domain>"
        )
        await libvirt.start_domain(GUEST)
        grant = _bind_and_grant(journal)

        ws = await connect(ws_url, max_size=1 << 20)
        answer = json.loads(await _send_grant_and_wait(ws, grant))
        assert answer == {"ok": True, "error": None}
        assert len(fake._open_sockets) == 1

        loop = asyncio.get_running_loop()
        peer = fake._open_sockets[0]
        peer.setblocking(False)
        await loop.sock_sendall(peer, b"RFB 003.008\n")
        banner = await ws.recv()
        await ws.send(b"\x03fdpass")
        received = await loop.sock_recv(peer, 64)
        await loop.sock_sendall(peer, received)
        echoed = await ws.recv()
        await ws.close()

    assert banner == b"RFB 003.008\n"
    assert received == b"\x03fdpass" and echoed == b"\x03fdpass"
    assert any(req.procedure == "domain_open_graphics_fd" for req in fake.requests)


async def test_console_relay_prefer_libvirt_fd_falls_back_to_unix_socket(tmp_path: Path) -> None:
    vnc_sock = tmp_path / "fallback.sock"
    received = bytearray()
    vnc_server = await _serve_unix_vnc(vnc_sock, received)

    try:
        async with _serve_relay(tmp_path, fd_broker_dir=None, prefer_libvirt_fd=True) as (ws_url, libvirt, journal):

            async def no_graphics_fd(*_a: object, **_k: object) -> int:
                raise NotSupportedError("unix transport required", code=ErrorNumber.NO_SUPPORT)

            libvirt.open_domain_graphics_fd = no_graphics_fd  # type: ignore[method-assign]
            await libvirt.define_domain(
                f"<domain type='kvm'><name>fallback</name><uuid>{GUEST}</uuid>"
                "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
                f"<devices><graphics type='vnc' socket='{vnc_sock}'/></devices></domain>"
            )
            await libvirt.start_domain(GUEST)
            grant = _bind_and_grant(journal)

            ws = await connect(ws_url, max_size=1 << 20)
            answer = json.loads(await _send_grant_and_wait(ws, grant))
            banner = await ws.recv()
            await ws.send(b"\x04fallback")
            echoed = await ws.recv()
            await ws.close()

        assert answer == {"ok": True, "error": None}
        assert banner == b"RFB 003.008\n"
        assert echoed == b"\x04fallback" and bytes(received) == b"\x04fallback"
    finally:
        vnc_server.close()
        await vnc_server.wait_closed()


async def _send_grant_and_wait(ws: object, grant: str) -> str | bytes:
    await ws.send(grant)  # type: ignore[attr-defined]
    return await ws.recv()  # type: ignore[attr-defined, no-any-return]
