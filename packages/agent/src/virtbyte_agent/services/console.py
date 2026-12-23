"""
Relay a guest's VNC console to the backend, and nothing else.

The backend sends one :class:`ConsoleGrant` over the mTLS WebSocket. The agent checks
it against its private journal (the VM is bound here, not deleted, not an older
generation), finds the guest's VNC port in libvirt's live definition, and connects to
that port on loopback only. From then on frames are copied untouched in both directions:
the agent never interprets RFB, and it connects nowhere the backend names.
"""

import asyncio
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from fastapi import WebSocket
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoDomainError, NotSupportedError
from libvirtpy.rpc.stream import AsyncRemoteStream
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.graphics import NoneListen, SocketListen, SpiceGraphics, VncGraphics
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect, WebSocketState

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.security.fdpass import open_fd_stream, open_passed_fd, open_unix_stream
from virtbyte_contracts.console import MAX_FRAME_BYTES, MAX_SESSION_BYTES, ConsoleAnswer, ConsoleGrant
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["ConsoleOptions", "ConsoleRelay"]

GRANT_WAIT_SECONDS: Final[float] = 5.0
CONNECT_SECONDS: Final[float] = 5.0
MAX_SESSIONS: Final[int] = 4
MS_PER_SECOND: Final[int] = 1000
LOOPBACK: Final[str] = "127.0.0.1"
POLICY_VIOLATION: Final[int] = 1008
GOING_AWAY: Final[int] = 1001


@dataclass(frozen=True, slots=True)
class _LibvirtFdTarget:
    graphics_index: int
    fallback: int | tuple[str, Path] | None = None


type _DisplayTarget = int | tuple[str, Path] | _LibvirtFdTarget
type _ConsoleTarget = _DisplayTarget | tuple[str, UUID]


@dataclass(frozen=True, slots=True)
class ConsoleOptions:
    """
    Optional graphics FD broker directory and libvirt FD preference.
    """

    fd_broker_dir: Path | None = None
    prefer_libvirt_fd: bool = False


class ConsoleRelay:
    """
    Serves console WebSockets for guests this agent owns.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        journal: CommandJournal,
        node_id: UUID,
        *,
        options: ConsoleOptions = ConsoleOptions(),
    ) -> None:
        """
        Create the relay.

        :param client: the libvirt connection.
        :param journal: the durable record of which VMs are bound to this node.
        :param node_id: this agent's identity.
        :param options: optional graphics FD broker and libvirt FD preference.
        """
        self._client = client
        self._journal = journal
        self._node_id = node_id
        self._fd_broker_dir = options.fd_broker_dir
        self._prefer_libvirt_fd = options.prefer_libvirt_fd

        self._slots = asyncio.Semaphore(MAX_SESSIONS)

    async def serve(self, websocket: WebSocket) -> None:
        """
        Run one console session until either side ends it.

        :param websocket: the accepted connection from the backend.
        """
        await websocket.accept()
        if self._slots.locked():
            await _refuse(websocket, "too many console sessions on this host")
            return

        async with self._slots:
            grant = await _read_grant(websocket)
            if grant is None:
                await _refuse(websocket, "no valid grant")
                return

            target = await self._authorize(grant)
            if isinstance(target, str):
                await _refuse(websocket, target)
                return
            await self._relay(websocket, grant, target)

    async def _authorize(self, grant: ConsoleGrant) -> _ConsoleTarget | str:
        """
        Decide whether the grant may open a console, and where.

        :param grant: what the backend asks for.
        :return: resolved console endpoint target or refusal reason.
        """
        if grant.node_id != self._node_id:
            return "the grant is for another node"
        if grant.expires_unix_ms <= time.time() * MS_PER_SECOND:
            return "the grant has expired"

        reason = await asyncio.to_thread(self._journal.console_refusal, grant)
        if reason is not None:
            return reason
        return await self._endpoint_target(grant)

    async def _endpoint_target(self, grant: ConsoleGrant) -> _ConsoleTarget | str:
        """
        Resolve the guest's local VNC, SPICE or serial PTY stream target.

        :param grant: authorized console grant.
        :return: endpoint target or refusal text.
        """
        try:
            domain = await self._client.lookup_domain(grant.libvirt_uuid)
            raw = await self._client.get_domain_state(domain)
        except NoDomainError:
            return "the guest does not exist"

        state = RUNTIME_STATES.get(raw, VmRuntimeState.UNKNOWN)
        if state not in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED):
            return f"the guest is {state.value}"

        if grant.protocol == "serial":
            return ("serial", grant.libvirt_uuid)

        if grant.protocol == "vnc" and self._fd_broker_dir is not None:
            broker_sock = self._fd_broker_dir / f"{grant.libvirt_uuid}.sock"
            if broker_sock.exists():
                return ("fd", broker_sock)

        return self._resolve_graphics_target(domain, grant.protocol)

    def _resolve_graphics_target(self, domain: Domain, protocol: str) -> _DisplayTarget | str:
        """
        Choose native libvirt FD passing or direct socket/TCP target for VNC/SPICE graphics.

        :param domain: the live domain.
        :param protocol: requested display protocol (``vnc`` or ``spice``).
        """
        matched = _graphics_device(domain, protocol)
        if matched is None:
            return f"the guest has no {protocol.upper()} display"

        index, display = matched
        has_none_listen = any(isinstance(listen, NoneListen) for listen in display.listens)
        direct = _display_target(domain, protocol)

        if has_none_listen:
            return _LibvirtFdTarget(index)
        if self._prefer_libvirt_fd:
            fallback = None if isinstance(direct, str) else direct
            return _LibvirtFdTarget(index, fallback=fallback)

        return direct

    async def _relay(self, websocket: WebSocket, grant: ConsoleGrant, target: _ConsoleTarget) -> None:
        """
        Connect to the guest's VNC, SPICE or serial console and proxy bytes until the end.

        :param websocket: the backend's connection.
        :param grant: the authorizing grant, which also bounds the lifetime.
        :param target: TCP port, UNIX socket, FD-passing target or serial UUID.
        """
        if isinstance(target, tuple) and isinstance(target[1], UUID):
            await self._relay_serial(websocket, grant, target[1])
            return

        display_target: _DisplayTarget = target
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                reader, writer = await self._connect_display(grant.libvirt_uuid, display_target)
        except LibvirtPyError, OSError, TimeoutError:
            await _refuse(websocket, "the guest's console is not reachable")
            return

        await websocket.send_text(ConsoleAnswer(ok=True).model_dump_json())
        remaining = grant.expires_unix_ms / MS_PER_SECOND - time.time()
        try:
            async with asyncio.timeout(max(remaining, 0)):
                await _copy(websocket, reader, writer)
        except TimeoutError:
            await _close(websocket, GOING_AWAY)
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def _connect_display(
        self, libvirt_uuid: UUID, target: _DisplayTarget
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """
        Open the stream for a VNC/SPICE display via libvirt FD passing or direct socket/TCP.

        :param libvirt_uuid: target guest domain UUID.
        :param target: resolved display target.
        """
        if not isinstance(target, _LibvirtFdTarget):
            return await _connect_target(target)

        try:
            fd = await self._client.open_domain_graphics_fd(libvirt_uuid, target.graphics_index)
        except NotSupportedError:
            if target.fallback is None:
                raise
            return await _connect_target(target.fallback)

        return await open_fd_stream(fd)

    async def _relay_serial(self, websocket: WebSocket, grant: ConsoleGrant, libvirt_uuid: UUID) -> None:
        """
        Open libvirt's domain serial console stream and proxy frames in both directions.

        :param websocket: backend console websocket.
        :param grant: authorizing console grant.
        :param libvirt_uuid: target guest domain UUID.
        """
        try:
            stream = await self._client.open_domain_console(libvirt_uuid)
        except LibvirtPyError as error:
            await _refuse(websocket, f"serial console unavailable: {error}")
            return

        await websocket.send_text(ConsoleAnswer(ok=True).model_dump_json())
        remaining = grant.expires_unix_ms / MS_PER_SECOND - time.time()
        try:
            async with asyncio.timeout(max(remaining, 0)):
                await _copy_stream(websocket, stream)
        except TimeoutError:
            await _close(websocket, GOING_AWAY)
        finally:
            with suppress(LibvirtPyError, OSError):
                await stream.close()


async def _read_grant(websocket: WebSocket) -> ConsoleGrant | None:
    """
    Read the grant, the one text frame the backend sends first.

    :param websocket: the backend's connection.
    :return: The grant, the one text frame the backend sends first.
    """
    try:
        async with asyncio.timeout(GRANT_WAIT_SECONDS):
            text = await websocket.receive_text()
        return ConsoleGrant.model_validate_json(text)
    except TimeoutError, WebSocketDisconnect, ValidationError, RuntimeError:
        return None


def _graphics_device(domain: Domain, protocol: str) -> tuple[int, VncGraphics | SpiceGraphics] | None:
    """
    Find the 0-based graphics device index and typed display element for ``protocol``.

    :param domain: the live domain.
    :param protocol: requested display protocol (``vnc`` or ``spice``).
    :return: The 0-based graphics device index and typed display element for ``protocol``.
    """
    graphics = domain.devices.graphics if domain.devices else []
    target_cls = SpiceGraphics if protocol == "spice" else VncGraphics
    for index, device in enumerate(graphics):
        if isinstance(device, target_cls):
            return index, device
    return None


def _display_target(domain: Domain, protocol: str) -> int | tuple[str, Path] | str:
    """
    Return the VNC or SPICE UNIX socket or loopback TCP port from a domain definition.

    :param domain: the live domain.
    :param protocol: requested display protocol (``vnc`` or ``spice``).
    :return: The VNC or SPICE UNIX socket or loopback TCP port from a domain definition.
    """
    matched = _graphics_device(domain, protocol)
    if matched is None:
        return f"the guest has no {protocol.upper()} display"

    _, display = matched

    if isinstance(display, VncGraphics) and display.socket:
        return ("unix", Path(display.socket))
    for listen in display.listens:
        if isinstance(listen, SocketListen) and listen.socket:
            return ("unix", Path(listen.socket))

    if display.listen not in (LOOPBACK, None) or not display.port or display.port < 1:
        return f"the guest's {protocol.upper()} display is not a local port"
    return display.port


async def _copy_stream(websocket: WebSocket, stream: AsyncRemoteStream) -> None:
    """
    Copy bidirectional serial console bytes between ``websocket`` and libvirt ``AsyncRemoteStream``.

    :param websocket: backend console websocket.
    :param stream: open libvirt console stream.
    """
    total = 0

    async def to_guest() -> None:
        """
        Forward input to the guest until disconnect or the session byte limit is reached.

        :return: None when forwarding or monitoring has finished.
        """
        nonlocal total
        # layout-while: Receive WebSocket messages until a disconnect or byte budget is reached.
        while True:
            message = await websocket.receive()
            data = message.get("bytes")
            if data is None and isinstance(message.get("text"), str):
                data = message["text"].encode("utf-8")
            if message["type"] == "websocket.disconnect" or data is None:
                return

            total += len(data)
            if len(data) > MAX_FRAME_BYTES or total > MAX_SESSION_BYTES:
                return
            await stream.write(data)

    async def to_browser() -> None:
        """
        Forward guest output to the browser until disconnect or the session byte limit is reached.

        :return: None when forwarding or monitoring has finished.
        """
        nonlocal total
        async for chunk in read_chunks(stream.read, MAX_FRAME_BYTES):
            total += len(chunk)
            if total > MAX_SESSION_BYTES:
                return
            await websocket.send_bytes(chunk)

    jobs = [asyncio.create_task(to_guest()), asyncio.create_task(to_browser())]
    try:
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    await _close(websocket, 1000)


async def _connect_target(target: int | tuple[str, Path]) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Open the transport stream to the target VNC endpoint.

    :param target: TCP port number or ``("fd" | "unix", Path)`` tuple.
    """
    if isinstance(target, int):
        return await asyncio.open_connection(LOOPBACK, target)
    kind, path = target
    if kind == "fd":
        return await open_passed_fd(path)
    return await open_unix_stream(path)


async def _copy(websocket: WebSocket, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """
    Copy frames both ways until one side closes or the session byte limit is hit.

    :param websocket: the backend's connection.
    :param reader: the VNC server's output.
    :param writer: the VNC server's input.
    """
    total = 0

    async def to_guest() -> None:
        """
        Forward input to the guest until disconnect or the session byte limit is reached.

        :return: None when forwarding or monitoring has finished.
        """
        nonlocal total
        # layout-while: Receive WebSocket messages until a disconnect or byte budget is reached.
        while True:
            message = await websocket.receive()
            data = message.get("bytes")
            if message["type"] == "websocket.disconnect" or data is None:
                return

            total += len(data)
            if len(data) > MAX_FRAME_BYTES or total > MAX_SESSION_BYTES:
                return
            writer.write(data)
            await writer.drain()

    async def to_browser() -> None:
        """
        Forward guest output to the browser until disconnect or the session byte limit is reached.

        :return: None when forwarding or monitoring has finished.
        """
        nonlocal total
        async for chunk in read_chunks(reader.read, MAX_FRAME_BYTES):
            total += len(chunk)
            if total > MAX_SESSION_BYTES:
                return
            await websocket.send_bytes(chunk)

    jobs = [asyncio.create_task(to_guest()), asyncio.create_task(to_browser())]
    try:
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for job in jobs:
            job.cancel()
        # Either side hanging up is the normal end; nothing to report from it.
        await asyncio.gather(*jobs, return_exceptions=True)
    await _close(websocket, 1000)


async def _refuse(websocket: WebSocket, reason: str) -> None:
    """
    Tell the backend why not, then close.

    :param websocket: the backend's connection.
    :param reason: a short, safe explanation.
    """
    answer = ConsoleAnswer(ok=False, error=reason[:256])
    with suppress(RuntimeError, WebSocketDisconnect):
        await websocket.send_text(answer.model_dump_json())
    await _close(websocket, POLICY_VIOLATION)


async def _close(websocket: WebSocket, code: int) -> None:
    """
    Close the connection if it is still open.

    :param websocket: the backend's connection.
    :param code: the WebSocket close code.
    """
    if websocket.application_state is WebSocketState.CONNECTED:
        with suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code)
