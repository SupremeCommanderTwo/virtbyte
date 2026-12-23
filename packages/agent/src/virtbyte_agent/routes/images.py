"""
``HEAD`` and ``PUT /v1/images/{sha256}``: the verified image cache a provisioning agent keeps.
"""

import asyncio
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request, Response, status

from virtbyte_agent.dependencies import get_image_cache, get_image_upload_lock
from virtbyte_agent.errors import ImageLengthError
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_contracts.agent import IMAGES_PATH

__all__ = ["MAX_IMAGE_BYTES", "router"]

MAX_IMAGE_BYTES: Final[int] = 2 << 30

router = APIRouter(prefix=IMAGES_PATH)


@router.head("/{sha256}")
async def has_image(sha256: str, cache: Annotated[ImageCache, Depends(get_image_cache)]) -> Response:
    """
    Tell whether a verified image is cached, and how large it is.

    :param sha256: the image's digest.
    :param cache: the image cache.
    """
    size = await asyncio.to_thread(cache.verified_size, sha256)
    if size is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(status_code=status.HTTP_200_OK, headers={"x-image-bytes": str(size)})


@router.put("/{sha256}", status_code=status.HTTP_204_NO_CONTENT)
async def put_image(
    sha256: str,
    request: Request,
    cache: Annotated[ImageCache, Depends(get_image_cache)],
    lock: Annotated[asyncio.Lock, Depends(get_image_upload_lock)],
) -> None:
    """
    Store an uploaded image if its length and digest are exactly as declared.

    :param sha256: the digest the bytes must have.
    :param request: the request, whose body is the file and whose length is declared.
    :param cache: the image cache.
    :param lock: lets one transfer run at a time.
    """
    async with lock:
        await cache.store(sha256, _declared_length(request), request.stream())


def _declared_length(request: Request) -> int:
    """
    Return the declared length of an upload.

    :param request: the upload request.
    :raises ImageLengthError: if it is missing, zero or beyond the limit.
    :return: The declared length of an upload.
    """
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or not 0 < int(declared) <= MAX_IMAGE_BYTES:
        raise ImageLengthError(declared)
    return int(declared)
