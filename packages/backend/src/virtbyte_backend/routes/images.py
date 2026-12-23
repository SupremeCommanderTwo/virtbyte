"""
The images HTTP API: reserve, upload, read.
"""

import asyncio
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, status

from virtbyte_backend.dependencies import (
    get_image_service,
    get_image_worker,
    get_request_id,
    get_upload_slots,
    platform_admin,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.list_queries import ImageQuery
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.routes.uploads import declared_upload_length, require_octet_stream, stream_upload_body
from virtbyte_backend.schemas.images import ImagePage, ImageReserve, ImageUrlPullRequest, ImageView
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.services.images import ImageService
from virtbyte_backend.workers.images import ImageWorker

__all__ = ["router"]

MAX_SEARCH_LENGTH: Final[int] = 128

router = APIRouter(prefix="/api/v1/projects/{project_id}/images", tags=["images"])


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def reserve_image(
    project_id: UUID,
    body: ImageReserve,
    principal: Annotated[Principal, Depends(platform_admin)],
    images: Annotated[ImageService, Depends(get_image_service)],
) -> ImageView:
    """
    Reserve a version for an upload; platform admins only.

    :param project_id: the project.
    :param body: the name and the checksum and size the bytes must have.
    :param principal: the caller, who must be a platform admin.
    :param images: the image service.
    :raises HTTPException: 403, 404 or 409 (limits), 503 without image storage.
    """
    return await images.reserve(project_id, body, actor=principal.actor)


@router.post("/pull-url", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def pull_image_from_url(
    project_id: UUID,
    body: ImageUrlPullRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    images: Annotated[ImageService, Depends(get_image_service)],
) -> ImageView:
    """
    Pull a remote HTTP(S) boot image straight into a host agent's libvirt storage pool.

    :param project_id: project UUID.
    :param body: source URL, target node/pool, and optional digest/size verification.
    :param principal: platform admin caller.
    :param images: image service.
    """
    return await images.pull_from_url(project_id, body, actor=principal.actor, owner_user_id=principal.user_id)


@router.put("/{image_id}/content", dependencies=[Depends(require_csrf), Depends(platform_admin)])
async def upload_image(
    project_id: UUID,
    image_id: UUID,
    request: Request,
    images: Annotated[ImageService, Depends(get_image_service)],
    image_worker: Annotated[ImageWorker | None, Depends(get_image_worker)],
    _request_id: Annotated[str, Depends(get_request_id)],
    upload_slots: Annotated[asyncio.Semaphore, Depends(get_upload_slots)],
    background_tasks: BackgroundTasks,
) -> ImageView:
    """
    Upload exactly the reserved bytes; the backend hashes what it receives.

    :param project_id: the project.
    :param image_id: the reserved version.
    :param request: the request, whose body is the raw image.
    :param images: the image service.
    :param image_worker: the image validation worker, if configured.
    :param _request_id: correlates logs with this request.
    :param upload_slots: bounds how many uploads stream at once.
    :param background_tasks: wakes the validation worker once the upload is committed.
    :raises HTTPException: 403, 404, 409, 415, 429 or 503.
    """
    require_octet_stream(request, upload_slots)

    async with upload_slots:
        image = await images.upload(
            project_id,
            image_id,
            stream_upload_body(request, domain_error_on_disconnect=True),
            declared_upload_length(request),
        )

    if image.state == ImageState.PENDING and image_worker is not None:
        background_tasks.add_task(image_worker.wake)

    return image


@router.get("", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def list_images(
    page: Annotated[ForwardPageParams, Depends()],
    project_id: UUID,
    images: Annotated[ImageService, Depends(get_image_service)],
    search: Annotated[str | None, Query(max_length=MAX_SEARCH_LENGTH)] = None,
    ready_only: bool = False,
) -> ImagePage:
    """
    List the project's image versions.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param images: the image service.
    :param search: literal, case-insensitive text matched in names and ids.
    :param ready_only: only READY versions.
    :return: The project's image versions.
    """
    return await images.list_images(
        project_id, ImageQuery(search=search, ready_only=ready_only, after=page.after, limit=page.limit)
    )


@router.get("/{image_id}", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def get_image(
    project_id: UUID,
    image_id: UUID,
    images: Annotated[ImageService, Depends(get_image_service)],
) -> ImageView:
    """
    Return one image version.

    :param project_id: the project.
    :param image_id: the version.
    :param images: the image service.
    :raises HTTPException: 404 if it is not in the project.
    :return: One image version.
    """
    return await images.get_image(project_id, image_id)


@router.delete("/{image_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_image(
    project_id: UUID,
    image_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    images: Annotated[ImageService, Depends(get_image_service)],
) -> None:
    """
    Delete an unreferenced image version and its backing libvirt pool volume or backend store artifact.

    :param project_id: project UUID.
    :param image_id: image version UUID.
    :param principal: platform admin caller.
    :param images: image service.
    """
    await images.delete_image(project_id, image_id, actor=principal.actor)
