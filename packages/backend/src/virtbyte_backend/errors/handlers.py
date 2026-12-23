"""
The table that turns domain errors into HTTP answers, and the handlers that apply it.
"""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from virtbyte_backend.errors import (
    backups,
    clusters,
    common,
    compute,
    enrollment,
    extensions,
    identity,
    images,
    libraries,
    management,
    networking,
    nodes,
    projects,
    snapshots,
    storage,
    templates,
)

__all__ = ["ERRORS", "install_error_handlers"]

# Every area's answers. Handlers are found by the error's class hierarchy, so the order does not matter and a
# subclass may have a more specific answer than its base.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    **backups.ERRORS,
    **clusters.ERRORS,
    **compute.ERRORS,
    **enrollment.ERRORS,
    **extensions.ERRORS,
    **identity.ERRORS,
    **images.ERRORS,
    **libraries.ERRORS,
    **management.ERRORS,
    **networking.ERRORS,
    **nodes.ERRORS,
    **common.ERRORS,
    **projects.ERRORS,
    **snapshots.ERRORS,
    **storage.ERRORS,
    **templates.ERRORS,
}


def install_error_handlers(app: FastAPI) -> None:
    """
    Register a handler for every mapped domain error.

    :param app: the application to extend.
    """
    for error_type, (code, detail) in ERRORS.items():
        app.add_exception_handler(error_type, _handler(code, detail))


def _handler(code: int, detail: str | None) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    """
    Build a handler that answers with a fixed status and message.

    :param code: the HTTP status.
    :param detail: the message; ``None`` uses the error's own text, which only
        errors written for callers may do.
    :return: A handler that answers with a fixed status and message.
    """

    async def handle(_request: Request, error: Exception) -> JSONResponse:
        """
        Answer one mapped error.

        :param _request: the request that failed.
        :param error: the domain error.
        """
        message = str(error) if detail is None else detail.replace("{error}", str(error))
        return JSONResponse({"detail": message}, status_code=code)

    return handle
