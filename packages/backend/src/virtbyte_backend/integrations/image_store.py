"""
Where image bytes live: a private directory tree owned by the backend.
"""

import os
import shutil
import stat
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.file_digest import StreamSizeError, copy_hashed_stream

__all__ = ["ImageStore", "StoreError", "Upload"]

DIRECTORY_MODE: Final[int] = 0o700
FILE_MODE: Final[int] = 0o600
SUBDIRECTORIES: Final[tuple[str, ...]] = ("uploads", "work", "artifacts")


class StoreError(VirtbyteError):
    """
    The image directory is unsafe or an upload broke its declared bounds.
    """


@dataclass(frozen=True, slots=True)
class Upload:
    """
    What an upload actually delivered.
    """

    size: int
    sha256: str


class ImageStore:
    """
    Creates workspaces and artifacts under one private root.

    Every path is built here from UUIDs and an epoch, never from user input, and is
    returned relative to the root so the database stores nothing machine-specific.
    """

    def __init__(self, root: Path) -> None:
        """
        Open the store, creating and checking its directories.

        :param root: the image directory; absolute, private (0700) and not a symlink.
        :raises StoreError: if it is relative or unsafe.
        """
        if not root.is_absolute():
            raise StoreError("the image directory must be an absolute path")

        self._root = root
        _private(root)
        for name in SUBDIRECTORIES:
            _private(root / name)

    @property
    def root(self) -> Path:
        """
        Return the configured private root directory of the store.

        :return: The configured private root directory of the store.
        """
        return self._root

    @staticmethod
    def source_path(image_id: UUID, epoch: int) -> str:
        """
        Return the relative path of an upload's source file.

        :param image_id: the image version.
        :param epoch: the upload's claim epoch.
        :return: The relative path of an upload's source file.
        """
        return f"uploads/{image_id}-{epoch}/source"

    @staticmethod
    def work_directory(image_id: UUID, epoch: int) -> str:
        """
        Return the relative path of a validation workspace.

        :param image_id: the image version.
        :param epoch: the validation's claim epoch.
        :return: The relative path of a validation workspace.
        """
        return f"work/{image_id}-{epoch}"

    @staticmethod
    def artifact_path(image_id: UUID, epoch: int) -> str:
        """
        Return the relative path of a normalized artifact.

        :param image_id: the image version.
        :param epoch: the validation's claim epoch.
        :return: The relative path of a normalized artifact.
        """
        return f"artifacts/{image_id}-{epoch}.qcow2"

    def absolute(self, relative: str) -> Path:
        """
        Resolve a stored relative path, refusing anything outside the root.

        :param relative: a path built by this store.
        :raises StoreError: if it would leave the root.
        :return: A stored relative path, refusing anything outside the root.
        """
        path = (self._root / relative).resolve()
        if not path.is_relative_to(self._root.resolve()):
            raise StoreError("path escapes the image directory")

        return path

    def prepare(self, relative_directory: str) -> Path:
        """
        Create a private, empty directory for one operation.

        :param relative_directory: a directory path built by this store.
        """
        directory = self.absolute(relative_directory)
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(mode=DIRECTORY_MODE, parents=True)
        return directory

    async def receive(self, relative_file: str, chunks: AsyncIterator[bytes], expected: int) -> Upload:
        """
        Write an upload to disk, counting and hashing what actually arrives.

        :param relative_file: the file to create inside its own private directory.
        :param chunks: the request body.
        :param expected: the declared size; one byte more aborts the upload.
        :raises StoreError: if the body is longer than declared.
        """
        path = self.absolute(relative_file)
        self.prepare(str(Path(relative_file).parent))

        descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            try:
                digest, size = await copy_hashed_stream(chunks, handle, expected)
            except StreamSizeError as error:
                raise StoreError("the upload is longer than declared") from error

            handle.flush()
            os.fsync(handle.fileno())

        return Upload(size, digest)

    def remove(self, relative: str) -> None:
        """
        Delete a file or directory tree this store created, if it exists.

        :param relative: a path built by this store.
        """
        path = self.absolute(relative)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            return

        path.unlink(missing_ok=True)


def sync_file(path: Path) -> None:
    """
    Flush a file and its directory entry to disk.

    :param path: the file.
    """
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _private(directory: Path) -> None:
    """
    Create a directory if missing and require it to be private and ours.

    :param directory: the directory.
    :raises StoreError: if it is a symlink, foreign, or accessible to others.
    """
    if not directory.exists():
        directory.mkdir(mode=DIRECTORY_MODE)
        directory.chmod(DIRECTORY_MODE)

    status = directory.lstat()
    if stat.S_ISLNK(status.st_mode) or not stat.S_ISDIR(status.st_mode):
        raise StoreError(f"{directory} must be a real directory")

    if status.st_uid != os.getuid() or stat.S_IMODE(status.st_mode) != DIRECTORY_MODE:
        raise StoreError(f"{directory} must be owned by this user with mode 0700")
