"""
Errors about managed VMs, tasks and the admission of requests that change them.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "ComputeError",
    "ConsoleRefusedError",
    "DiskNotFoundError",
    "GenerationConflictError",
    "GuestAlreadyManagedError",
    "GuestNotDiscoveredError",
    "IdempotencyConflictError",
    "ImageUnavailableError",
    "InvalidGuestError",
    "NodeUnavailableError",
    "NotAuthorizedError",
    "PairInvalidError",
    "PlacementRefusedError",
    "ProjectMissingError",
    "QuotaExceededError",
    "TaskNotFoundError",
    "TaskNotHeldError",
    "UserQuotaExceededError",
    "VmBusyError",
    "VmNotAdoptedError",
    "VmNotFoundError",
]


class ComputeError(VirtbyteError):
    """
    Base of the errors a compute request can fail with.
    """


class ProjectMissingError(ComputeError):
    """
    No such project.
    """


class VmNotFoundError(ComputeError):
    """
    No such managed VM in the project.
    """


class DiskNotFoundError(ComputeError):
    """
    No such virtual disk in the project.
    """


class TaskNotFoundError(ComputeError):
    """
    No such task in the project.
    """


class GuestNotDiscoveredError(ComputeError):
    """
    The node has not reported that guest.
    """


class InvalidGuestError(ComputeError):
    """
    The guest's reported size cannot be managed.
    """


class GuestAlreadyManagedError(ComputeError):
    """
    The guest already belongs to a managed VM.
    """


class QuotaExceededError(ComputeError):
    """
    Adopting would exceed a project limit; the message names the limit.
    """


class UserQuotaExceededError(QuotaExceededError):
    """
    The requested allocation would exceed a user's configured quota; the message names the limit.
    """


class NodeUnavailableError(ComputeError):
    """
    The node cannot take the command now; the message says why.
    """


class VmNotAdoptedError(ComputeError):
    """
    The agent has not yet verified and bound the guest.
    """


class VmBusyError(ComputeError):
    """
    The VM already has an unfinished task.
    """


class GenerationConflictError(ComputeError):
    """
    The caller's view of the VM is out of date.
    """


class IdempotencyConflictError(ComputeError):
    """
    The Idempotency-Key was used for a different request.
    """


class TaskNotHeldError(ComputeError):
    """
    Only a held start or shutdown without a successor can be retried.
    """


class PlacementRefusedError(ComputeError):
    """
    No acceptable node, pool and network; the message says why.
    """


class ImageUnavailableError(ComputeError):
    """
    The image is not a READY version of the project, or does not fit the disk.
    """


class PairInvalidError(ComputeError):
    """
    A pool or network is unknown, or the two are not on the same node.
    """


class NotAuthorizedError(ComputeError):
    """
    The actor no longer holds the authority the request needs.
    """


class ConsoleRefusedError(ComputeError):
    """
    The console cannot be opened now; the message is safe to show.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    ComputeError: (status.HTTP_409_CONFLICT, "conflict"),
    ProjectMissingError: (status.HTTP_404_NOT_FOUND, "not found"),
    VmNotFoundError: (status.HTTP_404_NOT_FOUND, "not found"),
    DiskNotFoundError: (status.HTTP_404_NOT_FOUND, "not found"),
    TaskNotFoundError: (status.HTTP_404_NOT_FOUND, "not found"),
    GuestNotDiscoveredError: (status.HTTP_404_NOT_FOUND, "the node has not reported that guest"),
    InvalidGuestError: (status.HTTP_422_UNPROCESSABLE_CONTENT, "the guest cannot be managed"),
    GuestAlreadyManagedError: (status.HTTP_409_CONFLICT, "the guest is already managed"),
    QuotaExceededError: (status.HTTP_409_CONFLICT, "project quota exceeded: {error}"),
    UserQuotaExceededError: (status.HTTP_409_CONFLICT, "user quota exceeded: {error}"),
    NodeUnavailableError: (status.HTTP_409_CONFLICT, None),
    VmNotAdoptedError: (status.HTTP_409_CONFLICT, "the guest is not adopted yet"),
    VmBusyError: (status.HTTP_409_CONFLICT, "the VM has an unfinished task"),
    GenerationConflictError: (status.HTTP_409_CONFLICT, "the VM changed; reload and retry"),
    IdempotencyConflictError: (status.HTTP_409_CONFLICT, "the Idempotency-Key was used for a different request"),
    TaskNotHeldError: (status.HTTP_409_CONFLICT, "only a held start or shutdown can be retried"),
    PlacementRefusedError: (status.HTTP_409_CONFLICT, None),
    ImageUnavailableError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
    PairInvalidError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
    NotAuthorizedError: (status.HTTP_403_FORBIDDEN, "platform admin required"),
    ConsoleRefusedError: (status.HTTP_409_CONFLICT, None),
}
