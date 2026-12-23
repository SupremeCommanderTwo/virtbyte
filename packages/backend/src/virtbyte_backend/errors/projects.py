"""
Errors about projects.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = ["ERRORS", "ProjectExistsError", "ProjectForbiddenError", "ProjectNotFoundError"]


class ProjectNotFoundError(VirtbyteError):
    """
    No such project, or the principal may not know it exists.
    """


class ProjectForbiddenError(VirtbyteError):
    """
    The principal sees the project but lacks the permission the request needs.
    """


class ProjectExistsError(VirtbyteError):
    """
    A project with this name exists already (names ignore case).
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    ProjectNotFoundError: (status.HTTP_404_NOT_FOUND, "project not found"),
    ProjectForbiddenError: (status.HTTP_403_FORBIDDEN, "insufficient role"),
    ProjectExistsError: (status.HTTP_409_CONFLICT, "project name in use"),
}
