"""
Errors about force-stop, configuration, deletion and cleanup of platform-made VMs.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = ["ERRORS", "ConfirmationError", "DiscoveredVmNotFoundError", "NotManagedError", "VmStateError"]


class DiscoveredVmNotFoundError(VirtbyteError):
    """
    No such discovered VM.
    """


class ConfirmationError(VirtbyteError):
    """
    The typed confirmation does not match the VM's name.
    """


class NotManagedError(VirtbyteError):
    """
    The VM is not a live, platform-created VM, so this command cannot apply.
    """


class VmStateError(VirtbyteError):
    """
    The guest is not in the power state the command needs.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    DiscoveredVmNotFoundError: (status.HTTP_404_NOT_FOUND, "vm not found"),
    ConfirmationError: (status.HTTP_422_UNPROCESSABLE_CONTENT, "the typed name does not match"),
    NotManagedError: (status.HTTP_409_CONFLICT, "this command does not apply to that VM"),
    VmStateError: (status.HTTP_409_CONFLICT, "the guest must be stopped, not {error}"),
}
