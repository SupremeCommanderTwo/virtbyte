"""
Errors about offline snapshots.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = ["ERRORS", "SnapshotLimitError", "SnapshotNameTakenError", "SnapshotNotFoundError", "SnapshotStateError"]


class SnapshotNotFoundError(VirtbyteError):
    """
    No such snapshot on this VM.
    """


class SnapshotStateError(VirtbyteError):
    """
    The snapshot is in a state that does not allow this command.
    """


class SnapshotLimitError(VirtbyteError):
    """
    The VM already has the most snapshots it may hold.
    """


class SnapshotNameTakenError(VirtbyteError):
    """
    The VM already has a snapshot with that name.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    SnapshotNotFoundError: (status.HTTP_404_NOT_FOUND, "snapshot not found"),
    SnapshotStateError: (status.HTTP_409_CONFLICT, "the snapshot is {error}"),
    SnapshotLimitError: (status.HTTP_409_CONFLICT, "the VM already has the most snapshots allowed"),
    SnapshotNameTakenError: (status.HTTP_409_CONFLICT, "that name is in use"),
}
