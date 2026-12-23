"""
Errors about templates.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "ImageNotReadyError",
    "TemplateConflictError",
    "TemplateNotFoundError",
    "TemplateProjectMissingError",
]


class TemplateProjectMissingError(VirtbyteError):
    """
    No such project.
    """


class TemplateNotFoundError(VirtbyteError):
    """
    No such template in the project.
    """


class ImageNotReadyError(VirtbyteError):
    """
    The image is unknown to the project, not READY, or larger than the disk.
    """


class TemplateConflictError(VirtbyteError):
    """
    A limit or an idempotency key stands in the way.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    TemplateProjectMissingError: (status.HTTP_404_NOT_FOUND, "project not found"),
    TemplateNotFoundError: (status.HTTP_404_NOT_FOUND, "template not found"),
    ImageNotReadyError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
    TemplateConflictError: (status.HTTP_409_CONFLICT, None),
}
