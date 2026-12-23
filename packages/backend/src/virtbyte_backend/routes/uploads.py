"""
Shared HTTP upload preflight and body-streaming helpers for image, ISO, and OVA routes.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Final, overload

from fastapi import HTTPException, Request, status
from starlette.requests import ClientDisconnect

from virtbyte_backend.errors import UploadInterruptedError

__all__ = ["OCTET_STREAM", "declared_upload_length", "require_octet_stream", "stream_upload_body"]

OCTET_STREAM: Final[str] = "application/octet-stream"


def require_octet_stream(request: Request, slots: asyncio.Semaphore) -> None:
    """
    Enforce ``application/octet-stream`` content type and upload concurrency limits.

    :param request: incoming HTTP upload request.
    :param slots: bounded semaphore guarding concurrent uploads.
    :raises HTTPException: 415 if media type differs, 429 if upload slots are saturated.
    """
    media_type = request.headers.get("content-type", "").split(";")[0].strip()
    if media_type != OCTET_STREAM:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, OCTET_STREAM)

    if slots.locked():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many uploads")


@overload
def declared_upload_length(request: Request, *, max_bytes: int) -> int:
    """
    Parse ``Content-Length`` requiring an integer within ``max_bytes``.

    :param request: incoming HTTP upload request.
    :param max_bytes: maximum allowed byte count.
    """


@overload
def declared_upload_length(request: Request, *, max_bytes: None = None) -> int | None:
    """
    Parse ``Content-Length`` as an optional non-negative integer.

    :param request: incoming HTTP upload request.
    :param max_bytes: optional upper bound (``None`` leaves length optional).
    """


def declared_upload_length(request: Request, *, max_bytes: int | None = None) -> int | None:
    """
    Parse ``Content-Length``, optionally enforcing a positive upper bound ``max_bytes``.

    :param request: incoming HTTP upload request.
    :param max_bytes: optional maximum allowed byte count; when set, requires valid length.
    :raises HTTPException: 400 if ``max_bytes`` is set and header is missing or out of range.
    """
    raw = request.headers.get("content-length", "")
    parsed = int(raw) if raw.isdigit() else None
    if max_bytes is None:
        return parsed

    within_limit = parsed is not None and 0 < parsed <= max_bytes
    if not within_limit:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "valid Content-Length within limit required")

    return parsed


async def stream_upload_body(request: Request, *, domain_error_on_disconnect: bool = False) -> AsyncIterator[bytes]:
    """
    Stream HTTP request body chunks and surface client disconnects cleanly.

    :param request: incoming HTTP upload request.
    :param domain_error_on_disconnect: raise ``UploadInterruptedError`` instead of ``HTTPException`` on disconnect.
    :raises UploadInterruptedError: if ``domain_error_on_disconnect`` is true and client disconnects.
    :raises HTTPException: 400 if ``domain_error_on_disconnect`` is false and client disconnects.
    :yields: The next byte chunk of the stream.
    """
    try:
        async for chunk in request.stream():
            if chunk:
                yield chunk
    except ClientDisconnect as error:
        if domain_error_on_disconnect:
            raise UploadInterruptedError("the client disconnected") from error

        raise HTTPException(status.HTTP_400_BAD_REQUEST, "upload interrupted") from error
