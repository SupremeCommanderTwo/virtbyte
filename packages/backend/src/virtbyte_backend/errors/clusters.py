"""
Errors about clusters.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = ["ERRORS", "ClusterExistsError", "ClusterNotFoundError"]


class ClusterNotFoundError(VirtbyteError):
    """
    No such cluster.
    """


class ClusterExistsError(VirtbyteError):
    """
    A cluster with this name exists already (names ignore case).
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    ClusterNotFoundError: (status.HTTP_404_NOT_FOUND, "cluster not found"),
    ClusterExistsError: (status.HTTP_409_CONFLICT, "cluster name in use"),
}
