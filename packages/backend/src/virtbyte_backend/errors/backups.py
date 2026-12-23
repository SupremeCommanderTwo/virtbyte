"""
Errors about VM backups and backup schedules.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "BackupNameTakenError",
    "BackupNotFoundError",
    "BackupScheduleNotFoundError",
    "BackupStateError",
]


class BackupNotFoundError(VirtbyteError):
    """
    No such backup for this VM.
    """


class BackupScheduleNotFoundError(VirtbyteError):
    """
    No such backup schedule for this VM.
    """


class BackupStateError(VirtbyteError):
    """
    The backup state does not allow this operation.
    """


class BackupNameTakenError(VirtbyteError):
    """
    A backup with this name already exists on the VM.
    """


ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    BackupNotFoundError: (status.HTTP_404_NOT_FOUND, "backup not found"),
    BackupScheduleNotFoundError: (status.HTTP_404_NOT_FOUND, "backup schedule not found"),
    BackupStateError: (status.HTTP_409_CONFLICT, "the backup is {error}"),
    BackupNameTakenError: (status.HTTP_409_CONFLICT, "that backup name is in use"),
}
