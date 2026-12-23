"""
Errors for QEMU guest agent, host device passthrough, backup targets, SSH keys, and cloud-init snippets.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "BackupTargetNotFoundError",
    "CloudInitSnippetNotFoundError",
    "ExtensionConflictError",
    "HostDeviceConflictError",
    "HostDeviceNotFoundError",
    "SshKeyNotFoundError",
]


class HostDeviceNotFoundError(VirtbyteError):
    """
    No such discovered host PCI or USB device.
    """


class HostDeviceConflictError(VirtbyteError):
    """
    Host device is already reserved by another VM or still attached.
    """


class BackupTargetNotFoundError(VirtbyteError):
    """
    No such offsite S3 backup replication target.
    """


class SshKeyNotFoundError(VirtbyteError):
    """
    No such SSH key in the project vault.
    """


class CloudInitSnippetNotFoundError(VirtbyteError):
    """
    No such cloud-init snippet in the project library.
    """


class ExtensionConflictError(VirtbyteError):
    """
    Resource name already exists or upstream S3/agent operation rejected the request.
    """


ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    HostDeviceNotFoundError: (status.HTTP_404_NOT_FOUND, "host device not found"),
    HostDeviceConflictError: (status.HTTP_409_CONFLICT, None),
    BackupTargetNotFoundError: (status.HTTP_404_NOT_FOUND, "backup target not found"),
    SshKeyNotFoundError: (status.HTTP_404_NOT_FOUND, "SSH key not found"),
    CloudInitSnippetNotFoundError: (status.HTTP_404_NOT_FOUND, "cloud-init snippet not found"),
    ExtensionConflictError: (status.HTTP_409_CONFLICT, None),
}
