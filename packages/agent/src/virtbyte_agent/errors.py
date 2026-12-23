"""
The errors the agent's endpoints answer with, and the table that turns them into HTTP answers.
"""

import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoStoragePoolError, NoStorageVolumeError

from virtbyte_agent.domain.operation_errors import (
    CaptureTooLargeError,
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
    UnsupportedCaptureError,
)
from virtbyte_agent.integrations.image_cache import ImageCacheError, InvalidDigestError
from virtbyte_contracts import VirtbyteError

__all__ = ["ERRORS", "ImageLengthError", "ImagesNotAcceptedError", "NotEnabledError", "install_error_handlers"]


class NotEnabledError(VirtbyteError):
    """
    The operator did not enable this part of the agent.
    """


class ImagesNotAcceptedError(VirtbyteError):
    """
    This agent does not provision, so it takes no images.
    """


class ImageLengthError(VirtbyteError):
    """
    An upload declared no length, or one beyond the limit.
    """


LOGGER = logging.getLogger(__name__)

# status and detail per error; a detail of None shows the error's own text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    LibvirtPyError: (status.HTTP_502_BAD_GATEWAY, "the hypervisor could not complete the request"),
    ResourceMissingError: (status.HTTP_404_NOT_FOUND, None),
    OperationConflictError: (status.HTTP_409_CONFLICT, None),
    InvalidOperationError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
    HypervisorError: (status.HTTP_502_BAD_GATEWAY, None),
    CaptureTooLargeError: (status.HTTP_413_CONTENT_TOO_LARGE, None),
    UnsupportedCaptureError: (status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, None),
    NotEnabledError: (status.HTTP_404_NOT_FOUND, "not enabled on this agent"),
    ImagesNotAcceptedError: (status.HTTP_404_NOT_FOUND, "images are not accepted"),
    NoStoragePoolError: (status.HTTP_404_NOT_FOUND, None),
    NoStorageVolumeError: (status.HTTP_404_NOT_FOUND, None),
    ImageLengthError: (status.HTTP_413_CONTENT_TOO_LARGE, "bad or missing length"),
    InvalidDigestError: (status.HTTP_400_BAD_REQUEST, "not a SHA-256 digest"),
    ImageCacheError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
}


def install_error_handlers(app: FastAPI) -> None:
    """
    Register a handler for every mapped error.

    :param app: the application to extend.
    """
    for error_type, (code, detail) in ERRORS.items():
        app.add_exception_handler(error_type, _handler(code, detail))


def _handler(code: int, detail: str | None) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    """
    Build a handler that answers with a fixed status and message.

    :param code: the HTTP status.
    :param detail: the message, or ``None`` for the error's own text.
    :return: A handler that answers with a fixed status and message.
    """

    async def handle(_request: Request, error: Exception) -> JSONResponse:
        """
        Answer one mapped error.

        :param _request: the request that failed.
        :param error: the error.
        """
        if code >= 500:
            LOGGER.error("Agent operation failed with status %s", code, exc_info=error)

        return JSONResponse({"detail": str(error) if detail is None else detail}, status_code=code)

    return handle
