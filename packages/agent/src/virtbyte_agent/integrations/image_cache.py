"""
The agent's private cache of image artifacts, keyed by their SHA-256.
"""

import os
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final

from virtbyte_agent.security.state import prepare_private_directory
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.file_digest import StreamSizeError, copy_hashed_stream, sha256_file

__all__ = [
    "ImageCache",
    "ImageCacheError",
    "InvalidDigestError",
]

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
FILE_MODE: Final[int] = 0o600


class ImageCacheError(VirtbyteError):
    """
    A cached image is missing, unverifiable, or an upload broke its bounds.
    """


class InvalidDigestError(ImageCacheError):
    """
    The name is not a lowercase SHA-256 digest.
    """


class ImageCache:
    """
    Stores verified immutable files; an entry is only ever complete and correct.
    """

    def __init__(self, directory: Path) -> None:
        """
        Open the cache in a private directory.

        :param directory: where entries live; mode 0700, owned by the agent user.
        :raises StateError: if the directory is unsafe.
        """
        prepare_private_directory(directory)
        self._directory = directory

    def path(self, sha256: str) -> Path:
        """
        Return the file an entry would live in.

        :param sha256: the lowercase hex digest.
        :raises InvalidDigestError: if it is not a SHA-256 digest.
        :return: The file an entry would live in.
        """
        if not SHA256_PATTERN.match(sha256):
            raise InvalidDigestError("not a SHA-256 digest")
        return self._directory / sha256

    def verified_size(self, sha256: str) -> int | None:
        """
        Return the size of an entry after hashing it again, or ``None``.

        The file is re-hashed on every use, so a tampered or damaged entry is never
        trusted: it is removed and reported as absent.

        :param sha256: the entry's digest.
        :return: The size of an entry after hashing it again, or ``None``.
        """
        path = self.path(sha256)
        if not path.is_file():
            return None

        digest, size = sha256_file(path)
        if digest != sha256:
            path.unlink(missing_ok=True)
            return None
        return size

    async def store(self, sha256: str, expected_bytes: int, chunks: AsyncIterator[bytes]) -> None:
        """
        Write an upload and keep it only if its length and digest are right.

        :param sha256: the digest the bytes must have.
        :param expected_bytes: the exact length they must have.
        :param chunks: the request body.
        :raises ImageCacheError: if the body is longer, shorter or has another digest.
        """
        final = self.path(sha256)
        partial = final.with_name(final.name + ".partial")
        descriptor = os.open(partial, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, FILE_MODE)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                try:
                    digest, size = await copy_hashed_stream(chunks, handle, expected_bytes)
                except StreamSizeError as error:
                    raise ImageCacheError("the image is longer than declared") from error

                handle.flush()
                os.fsync(handle.fileno())
            if size != expected_bytes or digest != sha256:
                raise ImageCacheError("the image does not match its checksum")
            partial.replace(final)
        finally:
            partial.unlink(missing_ok=True)
