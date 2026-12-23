"""
The agent's private state directory and the files that make up its identity.
"""

import fcntl
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from virtbyte_contracts import VirtbyteError

__all__ = ["AgentIdentity", "StateError", "load_identity", "locked_state", "prepare_private_directory", "write_private"]

DIRECTORY_MODE: Final[int] = 0o700
FILE_MODE: Final[int] = 0o600
KEY_FILE: Final[str] = "key.pem"
CSR_FILE: Final[str] = "csr.pem"
TARGET_FILE: Final[str] = "target.json"
CERTIFICATE_FILE: Final[str] = "agent.crt"
CLIENT_CA_FILE: Final[str] = "client-ca.pem"
MANIFEST_FILE: Final[str] = "enrollment.json"
LOCK_FILE: Final[str] = ".lock"


class StateError(VirtbyteError):
    """
    The state directory is unsafe, or its contents are inconsistent.
    """


class AgentIdentity:
    """
    The completed identity read from a state directory.
    """

    def __init__(self, directory: Path, manifest: dict[str, str]) -> None:
        """
        Describe an enrolled identity.

        :param directory: the state directory.
        :param manifest: the contents of ``enrollment.json``.
        """
        self.node_id = manifest["node_id"]
        self.certificate = directory / CERTIFICATE_FILE
        self.key = directory / KEY_FILE
        self.client_ca = directory / CLIENT_CA_FILE


@contextmanager
def locked_state(directory: Path) -> Iterator[Path]:
    """
    Create or check the state directory and lock it against other writers.

    The directory must be owned by this user, mode 0700, and not a symlink.

    :param directory: where the agent keeps its identity.
    :raises StateError: if the directory is unsafe or already locked.
    :yields: The locked private state directory.
    """
    _prepare(directory)
    descriptor = os.open(directory / LOCK_FILE, os.O_CREAT | os.O_RDWR, FILE_MODE)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise StateError("another enrollment is using this directory") from error
        yield directory
    finally:
        os.close(descriptor)


def load_identity(directory: Path) -> AgentIdentity | None:
    """
    Read a completed identity, if the directory holds one.

    :param directory: the state directory.
    :return: the identity, or ``None`` if enrollment never completed.
    :raises StateError: if the directory is unsafe or the manifest is unreadable.
    """
    manifest_path = directory / MANIFEST_FILE
    if not manifest_path.exists():
        return None

    _check_directory(directory)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise StateError("enrollment manifest is unreadable") from error
    return AgentIdentity(directory, manifest)


def write_private(path: Path, data: bytes) -> None:
    """
    Write a file atomically with mode 0600 and flush it to disk.

    :param path: the file to create or replace.
    :param data: its contents.
    """
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, FILE_MODE)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())

    temporary.replace(path)
    _sync_directory(path.parent)


def prepare_private_directory(directory: Path) -> None:
    """
    Create a private directory if missing, then require it to be safe.

    :param directory: the directory, which must end up owned by this user, mode 0700
        and not a symlink.
    :raises StateError: if it is unsafe.
    """
    _prepare(directory)


def _prepare(directory: Path) -> None:
    """
    Create the directory if missing, then check it.

    :param directory: the state directory.
    :raises StateError: if it is unsafe.
    """
    if not directory.exists():
        directory.mkdir(mode=DIRECTORY_MODE, parents=True)
    _check_directory(directory)


def _check_directory(directory: Path) -> None:
    """
    Require a real directory that only this user can use.

    :param directory: the state directory.
    :raises StateError: if it is a symlink, not ours, or accessible to others.
    """
    status = directory.lstat()
    if stat.S_ISLNK(status.st_mode) or not stat.S_ISDIR(status.st_mode):
        raise StateError("state directory must be a real directory")
    if status.st_uid != os.getuid():
        raise StateError("state directory must be owned by the current user")
    if stat.S_IMODE(status.st_mode) != DIRECTORY_MODE:
        raise StateError("state directory must have mode 0700")


def _sync_directory(directory: Path) -> None:
    """
    Flush a directory entry so a rename survives a crash.

    :param directory: the directory that holds the renamed file.
    """
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
