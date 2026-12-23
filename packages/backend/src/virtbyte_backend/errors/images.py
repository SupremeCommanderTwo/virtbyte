"""
Errors about image reservation, upload and validation.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "ImageLimitError",
    "ImageNotFoundError",
    "ImageProjectMissingError",
    "ImageRejectedError",
    "ImageStateError",
    "ImageStorageMissingError",
    "UploadFencedError",
    "UploadInProgressError",
    "UploadInterruptedError",
]


class ImageRejectedError(VirtbyteError):
    """
    The image is refused; ``code`` is a short, safe reason for the user.
    """

    def __init__(self, code: str) -> None:
        """
        Record the reason.

        :param code: a stable machine-readable reason.
        """
        super().__init__(code)
        self.code = code


class ImageProjectMissingError(VirtbyteError):
    """
    No such project.
    """


class ImageNotFoundError(VirtbyteError):
    """
    No such image version in the project.
    """


class ImageLimitError(VirtbyteError):
    """
    A per-project image limit would be exceeded.
    """


class ImageStateError(VirtbyteError):
    """
    The version's state does not allow an upload.
    """


class UploadInProgressError(VirtbyteError):
    """
    Another upload holds the version's lease.
    """


class UploadFencedError(VirtbyteError):
    """
    A newer epoch or a final state superseded this upload or validation.
    """


class ImageStorageMissingError(VirtbyteError):
    """
    Image storage is not configured on this backend.
    """


class UploadInterruptedError(VirtbyteError):
    """
    The client went away before the whole upload arrived.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    ImageProjectMissingError: (status.HTTP_404_NOT_FOUND, "project not found"),
    ImageNotFoundError: (status.HTTP_404_NOT_FOUND, "image not found"),
    ImageLimitError: (status.HTTP_409_CONFLICT, None),
    ImageStateError: (status.HTTP_409_CONFLICT, "upload not allowed now"),
    UploadInProgressError: (status.HTTP_409_CONFLICT, "upload not allowed now"),
    UploadFencedError: (status.HTTP_409_CONFLICT, "upload superseded"),
    ImageStorageMissingError: (status.HTTP_503_SERVICE_UNAVAILABLE, "image storage is not configured"),
}
