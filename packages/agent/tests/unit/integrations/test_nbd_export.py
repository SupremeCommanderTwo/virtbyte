"""
Bounded range reads, read-only NBD negotiation and cache/session failure behavior.
"""

import asyncio
import errno
import struct
from unittest.mock import AsyncMock

import pytest
from fastapi import WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from virtbyte_agent.integrations.nbd_export import NbdExport, serve_nbd
from virtbyte_agent.services.browser_media import BrowserMediaOptions, MediaReader
from virtbyte_contracts.browser_media import MAX_MEDIA_CHUNK, MediaRange


@pytest.mark.parametrize(
    "frame,size",
    [
        (b"bad", 4096),
        (struct.pack("!QI", 4000, 100), 4096),
        (struct.pack("!QI", 0, MAX_MEDIA_CHUNK + 1), 2 * MAX_MEDIA_CHUNK),
    ],
)
def test_invalid_media_range_is_refused(frame: bytes, size: int) -> None:
    """
    Reject malformed, out-of-bounds and oversized read requests.
    """
    with pytest.raises((ValueError, ValidationError)):
        MediaRange.from_frame(frame, size)


async def test_nbd_read_only_export_splits_requests_and_refuses_writes() -> None:
    """
    A local NBD client can read bounded blocks but never modify the browser ISO.
    """
    requests: list[MediaRange] = []

    async def read(span: MediaRange) -> bytes:
        requests.append(span)
        return bytes([0x42]) * span.length

    async with serve_nbd(NbdExport(4096, 1024, read)) as endpoint:
        reader, writer = await asyncio.open_connection("127.0.0.1", endpoint.port)
        try:
            greeting = await reader.readexactly(18)
            assert greeting[:8] == b"NBDMAGIC"
            name = endpoint.name.encode()
            writer.write(struct.pack("!I", 3) + struct.pack("!QII", 0x49484156454F5054, 1, len(name)) + name)
            await writer.drain()
            size, flags = struct.unpack("!QH", await reader.readexactly(10))
            assert size == 4096 and flags & 2

            writer.write(struct.pack("!IHHQQI", 0x25609513, 0, 0, 1, 512, 2048))
            await writer.drain()
            assert struct.unpack("!IIQ", await reader.readexactly(16)) == (0x67446698, 0, 1)
            assert await reader.readexactly(2048) == bytes([0x42]) * 2048
            assert requests == [MediaRange(offset=512, length=1024), MediaRange(offset=1536, length=1024)]

            writer.write(struct.pack("!IHHQQI", 0x25609513, 0, 1, 2, 0, 512) + bytes(512))
            await writer.drain()
            assert struct.unpack("!IIQ", await reader.readexactly(16)) == (0x67446698, errno.EPERM, 2)
            assert await reader.read() == b""
            assert len(requests) == 2
        finally:
            writer.close()
            await writer.wait_closed()


async def test_nbd_does_not_disclose_a_private_export_to_other_clients() -> None:
    """
    Reject incorrect export names before invoking the browser reader.
    """
    read = AsyncMock()
    async with serve_nbd(NbdExport(4096, 1024, read)) as endpoint:
        reader, writer = await asyncio.open_connection("127.0.0.1", endpoint.port)
        try:
            await reader.readexactly(18)
            name = b"wrong-name"
            writer.write(struct.pack("!I", 3) + struct.pack("!QII", 0x49484156454F5054, 1, len(name)) + name)
            await writer.drain()
            assert await reader.read() == b""
            read.assert_not_called()
        finally:
            writer.close()
            await writer.wait_closed()


async def test_media_reader_cache_and_disconnect() -> None:
    """
    Serve repeated reads from a bounded cache and fail any pending read on socket close.
    """
    socket = AsyncMock(spec=WebSocket)
    frames: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def receive() -> bytes:
        frame = await frames.get()
        if frame is None:
            raise WebSocketDisconnect()
        return frame

    async def send(frame: bytes) -> None:
        span = MediaRange.from_frame(frame, 4096)
        await frames.put(bytes([span.offset // 1024]) * span.length)

    socket.receive_bytes.side_effect = receive
    socket.send_bytes.side_effect = send
    media = MediaReader(socket, BrowserMediaOptions(1, 1024, 1024, 1, 1))
    receiver = asyncio.create_task(media.receive())
    try:
        first = MediaRange(offset=0, length=1024)
        second = MediaRange(offset=1024, length=1024)
        assert await media.read(first) == bytes(1024)
        assert await media.read(first) == bytes(1024)
        assert socket.send_bytes.await_count == 1
        assert await media.read(second) == b"\x01" * 1024
        assert await media.read(first) == bytes(1024)
        assert socket.send_bytes.await_count == 3

        await frames.put(None)
        await receiver
        with pytest.raises(ConnectionError, match="disconnected"):
            await media.read(first)
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)


async def test_media_reader_rejects_unsolicited_data() -> None:
    """
    A peer cannot place arbitrary bytes in the ISO cache before a read is requested.
    """
    socket = AsyncMock(spec=WebSocket)
    socket.receive_bytes.return_value = b"unsolicited"
    media = MediaReader(socket, BrowserMediaOptions(1, 1024, 1024, 1, 1))
    await media.receive()
    with pytest.raises(ConnectionError):
        await media.read(MediaRange(offset=0, length=512))
    socket.send_bytes.assert_not_called()
