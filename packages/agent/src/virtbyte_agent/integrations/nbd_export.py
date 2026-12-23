"""
A loopback, read-only fixed-newstyle NBD export for a single browser ISO.

The export name is unpredictable and never sent to the browser. Only reads and
negotiation needed by QEMU are supported. Requests are served serially and each
read is split into bounded chunks. See NBD's doc/proto.md for the wire format.
"""

import asyncio
import errno
import secrets
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Final

from virtbyte_contracts.browser_media import MAX_MEDIA_CHUNK, MediaRange

__all__ = ["NbdEndpoint", "NbdExport", "serve_nbd"]

_LOOPBACK: Final = "127.0.0.1"
_NBD_MAGIC: Final = 0x4E42444D41474943
_OPTIONS_MAGIC: Final = 0x49484156454F5054
_OPTION_REPLY_MAGIC: Final = 0x3E889045565A9
_REQUEST_MAGIC: Final = 0x25609513
_REPLY_MAGIC: Final = 0x67446698
_READ_ONLY_FLAGS: Final = 3
_MAX_OPTION: Final = 4096
_MAX_READ: Final = 32 << 20
_NEGOTIATION_SECONDS: Final = 10
_MAX_CONNECTIONS: Final = 2

type RangeReader = Callable[[MediaRange], Awaitable[bytes]]


@dataclass(frozen=True, slots=True)
class NbdEndpoint:
    """
    Private loopback NBD endpoint and unguessable export name.
    """

    port: int
    name: str


@dataclass(frozen=True, slots=True)
class NbdExport:
    """
    Immutable media size, bounded chunk size, and range reader.
    """

    size: int
    chunk: int
    read: RangeReader


@dataclass(frozen=True, slots=True)
class _Option:
    kind: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class _Request:
    flags: int
    command: int
    handle: int
    offset: int
    length: int


class _Connection:
    """
    One local NBD connection. Its reader is bounded by the export.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, export: NbdExport, name: str
    ) -> None:
        """
        Bind the private NBD connection.

        :param reader: Local NBD client input.
        :param writer: Local NBD client output.
        :param export: Read-only medium.
        :param name: Authorized export name.
        """
        self._reader = reader
        self._writer = writer
        self._export = export
        self._name = name.encode()

    async def serve(self) -> None:
        """
        Negotiate and serve reads until the local client disconnects.
        """
        async with asyncio.timeout(_NEGOTIATION_SECONDS):
            negotiated = await self._negotiate()

        if negotiated:
            await self._transmit()

    async def _negotiate(self) -> bool:
        """
        Enter fixed-newstyle negotiation, rejecting unsupported options.
        """
        await self._send(struct.pack("!QQH", _NBD_MAGIC, _OPTIONS_MAGIC, 3))
        flags = struct.unpack("!I", await self._reader.readexactly(4))[0]
        if flags & 1 == 0 or flags & ~3:
            return False

        # layout-while: Options end on GO, EXPORT_NAME, ABORT or the handshake deadline.
        while True:
            option = await self._option()
            result = await self._handle_option(option, flags)
            if result is not None:
                return result

    async def _option(self) -> _Option:
        """
        Read one length-bounded option.
        :return: Parsed option.
        """
        magic, kind, length = struct.unpack("!QII", await self._reader.readexactly(16))
        if magic != _OPTIONS_MAGIC or length > _MAX_OPTION:
            raise ValueError("invalid NBD option")

        return _Option(kind, await self._reader.readexactly(length))

    async def _handle_option(self, option: _Option, flags: int) -> bool | None:
        """
        Answer one option without exposing the private export to listing.

        :param option: Client negotiation option.
        :param flags: Negotiated client flags.
        :return: True to start transmission, False to close, None to continue.
        """
        if option.kind == 1:
            if option.payload != self._name:
                return False

            padding = b"" if flags & 2 else bytes(124)
            await self._send(struct.pack("!QH", self._export.size, _READ_ONLY_FLAGS) + padding)
            return True

        if option.kind == 2:
            await self._reply_option(option.kind, 1)
            return False

        if option.kind in (6, 7):
            return await self._go(option)

        await self._reply_option(option.kind, 0x80000001)
        return None

    async def _go(self, option: _Option) -> bool | None:
        """
        Answer INFO or GO with export geometry and read-only flags.

        :param option: INFO or GO payload.
        :return: Whether transmission starts, or None to continue negotiation.
        """
        if len(option.payload) < 6:
            raise ValueError("invalid NBD export request")

        length = struct.unpack_from("!I", option.payload)[0]
        if option.payload[4 : 4 + length] != self._name or len(option.payload) < length + 6:
            await self._reply_option(option.kind, 0x80000006)
            return None

        await self._reply_option(option.kind, 3, struct.pack("!HQH", 0, self._export.size, _READ_ONLY_FLAGS))
        await self._reply_option(option.kind, 3, struct.pack("!HIII", 3, 1, 4096, _MAX_READ))
        await self._reply_option(option.kind, 1)
        return True if option.kind == 7 else None

    async def _reply_option(self, kind: int, reply: int, payload: bytes = b"") -> None:
        """
        Write a negotiation reply.

        :param kind: Client option code.
        :param reply: Reply code.
        :param payload: Bounded reply bytes.
        """
        await self._send(struct.pack("!QIII", _OPTION_REPLY_MAGIC, kind, reply, len(payload)) + payload)

    async def _transmit(self) -> None:
        """
        Read and serve one request at a time until DISC or a broken connection.
        """
        # layout-while: NBD transmissions are an open-ended stream ending at DISC or disconnect.
        while True:
            request = await self._request()
            if request.command == 2:
                return

            await self._read(request)

    async def _request(self) -> _Request:
        """
        Read the fixed-size transmission request header.
        """
        magic, flags, command, handle, offset, length = struct.unpack("!IHHQQI", await self._reader.readexactly(28))
        if magic != _REQUEST_MAGIC:
            raise ValueError("invalid NBD request")

        return _Request(flags, command, handle, offset, length)

    async def _read(self, request: _Request) -> None:
        """
        Reject writes and send a read in bounded pieces; never buffer a full NBD request.

        :param request: Local client request.
        """
        if request.command != 0:
            await self._send(struct.pack("!IIQ", _REPLY_MAGIC, errno.EPERM, request.handle))
            raise ValueError("read-only NBD export")

        if request.flags or not 0 < request.length <= _MAX_READ or request.offset + request.length > self._export.size:
            await self._send(struct.pack("!IIQ", _REPLY_MAGIC, errno.EINVAL, request.handle))
            return

        await self._send(struct.pack("!IIQ", _REPLY_MAGIC, 0, request.handle))
        for offset in range(request.offset, request.offset + request.length, self._export.chunk):
            length = min(self._export.chunk, request.offset + request.length - offset)
            block = await self._export.read(MediaRange(offset=offset, length=length))
            if len(block) != length:
                raise ValueError("short browser ISO read")

            await self._send(block)

    async def _send(self, payload: bytes) -> None:
        """
        Send and drain one bounded response, respecting client backpressure.

        :param payload: Response bytes.
        """
        self._writer.write(payload)
        await self._writer.drain()


@asynccontextmanager
async def serve_nbd(export: NbdExport) -> AsyncIterator[NbdEndpoint]:
    """
    Serve a private, ephemeral NBD export on the host's loopback interface.

    :param export: Immutable medium and bounded range reader.
    :yields: The local endpoint only QEMU will use.
    """
    name = "virtbyte-browser-" + secrets.token_hex(24)
    active: set[asyncio.StreamWriter] = set()
    tasks: set[asyncio.Task[object]] = set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Limit local connections, and close unauthenticated or malformed NBD peers.

        :param reader: Local client input.
        :param writer: Local client output.
        """
        task = asyncio.current_task()
        if task is not None:
            tasks.add(task)

        try:
            if len(active) >= _MAX_CONNECTIONS:
                return

            active.add(writer)
            await _Connection(reader, writer, export, name).serve()
        except OSError, EOFError, TimeoutError, ValueError:
            return
        finally:
            active.discard(writer)
            if task is not None:
                tasks.discard(task)

            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, _LOOPBACK, 0, limit=MAX_MEDIA_CHUNK)
    try:
        sockets = server.sockets
        if not sockets:
            raise OSError("private NBD listener did not open")

        port = int(sockets[0].getsockname()[1])
        yield NbdEndpoint(port, name)
    finally:
        server.close()
        for writer in tuple(active):
            writer.close()

        for task in tuple(tasks):
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)
        await server.wait_closed()
