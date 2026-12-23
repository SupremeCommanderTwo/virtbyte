"""
Errors about nodes and their maintenance intent.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "InvalidMaintenanceReasonError",
    "MaintenanceConflictError",
    "NodeNotFoundError",
    "NodeRevokedError",
]


class NodeNotFoundError(VirtbyteError):
    """
    No such node.
    """


class NodeRevokedError(VirtbyteError):
    """
    The node was revoked and accepts no configuration changes.
    """


class MaintenanceConflictError(VirtbyteError):
    """
    The caller's version of the node's configuration is out of date.
    """


class InvalidMaintenanceReasonError(VirtbyteError, ValueError):
    """
    The maintenance reason does not suit the requested change.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    NodeNotFoundError: (status.HTTP_404_NOT_FOUND, "node not found"),
    NodeRevokedError: (status.HTTP_409_CONFLICT, "node changed or revoked"),
    MaintenanceConflictError: (status.HTTP_409_CONFLICT, "node changed or revoked"),
    InvalidMaintenanceReasonError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
}
