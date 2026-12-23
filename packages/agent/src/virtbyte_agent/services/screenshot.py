"""
Domain framebuffer screenshot capture and P6 PPM-to-PNG conversion.
"""

import asyncio
import re
import struct
import zlib
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoDomainError, NotSupportedError, OperationInvalidError

from virtbyte_agent.domain.operation_errors import (
    CaptureTooLargeError,
    HypervisorError,
    OperationConflictError,
    ResourceMissingError,
    UnsupportedCaptureError,
)
from virtbyte_contracts.console import DEFAULT_SCREEN

__all__ = ["MAX_SCREENSHOT_BYTES", "capture_domain_screenshot", "ppm_to_png"]

MAX_SCREENSHOT_BYTES: Final[int] = 16 << 20
MAX_DIMENSION: Final[int] = 8192
CAPTURE_TIMEOUT_SECONDS: Final[float] = 5.0
ALLOWED_STATES = frozenset({DomainState.RUNNING, DomainState.BLOCKED, DomainState.PAUSED})
PPM_TOKEN = re.compile(rb"(?:[ \t\r\n]++|#[^\n]*\n)*+([^ \t\r\n#]+)")
PNG_SIGNATURE: Final[bytes] = b"\x89PNG\r\n\x1a\n"
_SLOTS = asyncio.Semaphore(4)


async def capture_domain_screenshot(
    client: AsyncLibvirtClient, domain_uuid: UUID, *, screen: int = DEFAULT_SCREEN
) -> tuple[bytes, str]:
    """
    Capture the current display framebuffer of a running or paused domain as PNG or image bytes.

    :param client: connected libvirt daemon client.
    :param domain_uuid: target domain UUID.
    :param screen: screen index (default ``0``).
    :raises AgentOperationError: 404 when domain missing, 409 when stopped/no display, 502 on libvirt failure.
    """
    try:
        domain = await client.lookup_domain(domain_uuid)
        raw_state = await client.get_domain_state(domain)
    except NoDomainError as error:
        raise ResourceMissingError("domain not found") from error
    except LibvirtPyError as error:
        raise HypervisorError(f"libvirt error: {error}") from error

    if DomainState(int(raw_state)) not in ALLOWED_STATES:
        raise OperationConflictError("domain must be running or paused to capture screenshot")

    async with _SLOTS:
        data, mime = await _read_screenshot_stream(client, domain_uuid, screen=screen)

    if mime == "image/x-portable-pixmap" or data.startswith(b"P6"):
        try:
            return ppm_to_png(data), "image/png"
        except ValueError as error:
            raise HypervisorError(f"invalid PPM screenshot: {error}") from error

    if mime in ("image/png", "image/jpeg", "image/webp") or data.startswith(PNG_SIGNATURE):
        return data, "image/png" if data.startswith(PNG_SIGNATURE) else mime

    raise UnsupportedCaptureError(
        f"unsupported screenshot mime type: {mime or 'unknown'}",
    )


def ppm_to_png(raw: bytes) -> bytes:
    """
    Convert binary P6 PPM (``image/x-portable-pixmap``) pixels into standard RGBA/RGB PNG bytes.

    :param raw: raw P6 PPM image buffer with maxval 255.
    :raises ValueError: if header is invalid, dimensions exceed bounds, or pixel buffer is truncated.
    """
    tokens, offset = _parse_ppm_header(raw)
    magic, width_raw, height_raw, maxval_raw = tokens
    if magic != b"P6":
        raise ValueError("only P6 binary PPM is supported")

    width = int(width_raw)
    height = int(height_raw)
    maxval = int(maxval_raw)
    valid_dims = 1 <= width <= MAX_DIMENSION and 1 <= height <= MAX_DIMENSION
    if not valid_dims or maxval != 255:
        raise ValueError("unsupported PPM geometry or maxval")

    expected_len = width * height * 3
    pixels = memoryview(raw)[offset : offset + expected_len]
    if len(pixels) != expected_len:
        raise ValueError("truncated PPM pixel payload")

    stride = width * 3
    scanlines = bytearray()
    for row in range(height):
        scanlines.append(0)
        start = row * stride
        scanlines.extend(pixels[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(scanlines), level=6)
    return PNG_SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


async def _read_screenshot_stream(client: AsyncLibvirtClient, domain_uuid: UUID, *, screen: int) -> tuple[bytes, str]:
    """
    Read bounded screenshot bytes and MIME type from libvirt within a tight timeout.

    :param client: libvirt client.
    :param domain_uuid: domain UUID.
    :param screen: display index.
    :return: Bounded screenshot bytes and MIME type from libvirt within a tight timeout.
    """
    chunks = bytearray()
    try:
        async with asyncio.timeout(CAPTURE_TIMEOUT_SECONDS):
            async with await client.take_domain_screenshot(domain_uuid, screen) as stream:
                mime = str(getattr(stream, "reply", "") or "").split(";")[0].strip().lower()
                async for chunk in stream:
                    chunks.extend(chunk)
                    if len(chunks) > MAX_SCREENSHOT_BYTES:
                        raise CaptureTooLargeError(
                            "screenshot exceeded maximum allowed size",
                        )
    except (OperationInvalidError, NotSupportedError) as error:
        raise OperationConflictError(str(error)) from error
    except NoDomainError as error:
        raise ResourceMissingError("domain not found") from error
    except (LibvirtPyError, TimeoutError) as error:
        raise HypervisorError(f"screenshot failed: {error}") from error

    return bytes(chunks), mime


def _parse_ppm_header(raw: bytes) -> tuple[list[bytes], int]:
    """
    Parse the 4 ASCII header tokens (magic, width, height, maxval) and return payload start offset.

    :param raw: raw PPM bytes.
    :raises ValueError: if header terminates prematurely.
    """
    tokens: list[bytes] = []
    pos = 0
    for _ in range(4):
        match = PPM_TOKEN.match(raw, pos)
        if match is None:
            raise ValueError("incomplete PPM header")

        tokens.append(match[1])
        pos = match.end()

    if pos >= len(raw) or raw[pos : pos + 1] not in b" \t\r\n":
        raise ValueError("incomplete PPM header")

    return tokens, pos + 1


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """
    Encode one PNG chunk with length, type, payload, and CRC32.

    :param kind: 4-byte ASCII chunk type.
    :param payload: raw chunk body bytes.
    """
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)
