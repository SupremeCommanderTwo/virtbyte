"""
Streaming SHA-256 calculation shared by host and control-plane artifact stores.
"""

import hashlib
from collections.abc import AsyncIterable
from pathlib import Path
from typing import BinaryIO, Final

__all__ = ["StreamSizeError", "copy_hashed_stream", "sha256_file", "sha256_stream"]

HASH_BLOCK_BYTES: Final[int] = 1 << 20


class StreamSizeError(ValueError):
    """
    Incoming bytes exceeded the declared maximum length.
    """


async def copy_hashed_stream(
    chunks: AsyncIterable[bytes], handle: BinaryIO, limit: int | None = None
) -> tuple[str, int]:
    """
    Copy an async byte stream to a caller-owned file while hashing the written bytes.

    :param chunks: Source stream.
    :param handle: Writable binary file owned by the caller.
    :param limit: Maximum permitted byte count, or None for an unbounded copy.
    :raises StreamSizeError: If the input exceeds the limit before a write.
    :raises OSError: If writing fails.
    :return: SHA-256 hexadecimal digest and count of copied bytes.
    """
    digest = hashlib.sha256()
    size = 0
    async for chunk in chunks:
        size += len(chunk)
        if limit is not None and size > limit:
            raise StreamSizeError("stream exceeded declared size")

        digest.update(chunk)
        handle.write(chunk)

    return digest.hexdigest(), size


def sha256_file(path: Path) -> tuple[str, int]:
    """
    Hash a file and count the bytes actually read.

    :param path: File to read.
    :raises OSError: If the file cannot be opened or read.
    :return: SHA-256 hex digest and byte count.
    """
    with path.open("rb") as handle:
        return sha256_stream(handle)


def sha256_stream(handle: BinaryIO) -> tuple[str, int]:
    """
    Hash an open binary stream from its current position to EOF.

    :param handle: Caller-owned readable binary stream.
    :raises OSError: If the stream cannot be read.
    :return: SHA-256 hex digest and byte count.
    """
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: handle.read(HASH_BLOCK_BYTES), b""):
        digest.update(block)
        size += len(block)

    return digest.hexdigest(), size
