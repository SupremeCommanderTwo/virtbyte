"""
HTTP API routes for vSphere-style Content Libraries, feed sync/import, and OS Customization Specs.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    get_library_service,
    require_csrf,
    require_project_capability,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.domain.storage_transfer import ResourceAttribution
from virtbyte_backend.schemas.libraries import (
    ContentLibraryCreate,
    ContentLibraryItemCreate,
    ContentLibraryItemView,
    ContentLibrarySyncRequest,
    ContentLibrarySyncResult,
    ContentLibraryView,
    CustomizationRenderPreview,
    CustomizationRenderRequest,
    CustomizationSpecCreate,
    CustomizationSpecUpdate,
    CustomizationSpecView,
    LibraryImportRequest,
    LibraryImportResult,
)
from virtbyte_backend.services.libraries import LibraryService
from virtbyte_backend.services.libraries.catalog import LibraryItemRef

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["libraries"])


@router.get(
    "/content-libraries",
    response_model=list[ContentLibraryView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_content_libraries(
    project_id: UUID,
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> list[ContentLibraryView]:
    """
    List all local and subscribed Content Libraries in ``project_id``.

    :param project_id: owning project UUID.
    :param libraries: content library service.
    :return: All local and subscribed Content Libraries in ``project_id``.
    """
    return await libraries.list_libraries(project_id)


@router.post(
    "/content-libraries",
    response_model=ContentLibraryView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_content_library(
    project_id: UUID,
    body: ContentLibraryCreate,
    principal: Annotated[Principal, Depends(require_project_capability("image.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> ContentLibraryView:
    """
    Create a local or subscribed Content Library; requires ``image.manage``.

    :param project_id: owning project UUID.
    :param body: library metadata and optional HTTPS feed URL.
    :param principal: authenticated caller holding ``image.manage``.
    :param libraries: content library service.
    """
    return await libraries.create_library(project_id, body, actor=principal.actor)


@router.delete(
    "/content-libraries/{library_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_content_library(
    project_id: UUID,
    library_id: UUID,
    principal: Annotated[Principal, Depends(require_project_capability("image.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> None:
    """
    Delete a Content Library and its catalog entries; requires ``image.manage``.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param principal: authenticated caller holding ``image.manage``.
    :param libraries: content library service.
    """
    await libraries.delete_library(project_id, library_id, actor=principal.actor)


@router.get(
    "/content-libraries/{library_id}/items",
    response_model=list[ContentLibraryItemView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_content_library_items(
    project_id: UUID,
    library_id: UUID,
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> list[ContentLibraryItemView]:
    """
    List catalog items in ``library_id``.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param libraries: content library service.
    :return: The list of catalog items in ``library_id``.
    """
    return await libraries.list_items(project_id, library_id)


@router.post(
    "/content-libraries/{library_id}/items",
    response_model=ContentLibraryItemView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_content_library_item(
    project_id: UUID,
    library_id: UUID,
    body: ContentLibraryItemCreate,
    principal: Annotated[Principal, Depends(require_project_capability("image.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> ContentLibraryItemView:
    """
    Add a catalog entry to a Content Library; requires ``image.manage``.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param body: catalog entry descriptor.
    :param principal: authenticated caller holding ``image.manage``.
    :param libraries: content library service.
    """
    return await libraries.add_local_item(project_id, library_id, body, actor=principal.actor)


@router.delete(
    "/content-libraries/{library_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(require_project_capability("image.manage"))],
)
async def delete_content_library_item(
    project_id: UUID,
    library_id: UUID,
    item_id: UUID,
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> None:
    """
    Remove a catalog entry from ``library_id``; requires ``image.manage``.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param item_id: catalog item UUID.
    :param libraries: content library service.
    """
    await libraries.delete_item(project_id, library_id, item_id)


@router.post(
    "/content-libraries/{library_id}/sync",
    response_model=ContentLibrarySyncResult,
    dependencies=[Depends(require_csrf)],
)
async def sync_content_library(
    project_id: UUID,
    library_id: UUID,
    principal: Annotated[Principal, Depends(require_project_capability("image.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
    body: ContentLibrarySyncRequest | None = None,
) -> ContentLibrarySyncResult:
    """
    Synchronize a Content Library from its remote HTTPS feed or an inline manifest payload.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param principal: authenticated caller holding ``image.manage``.
    :param libraries: content library service.
    :param body: optional inline manifest for air-gapped sync.
    """
    return await libraries.sync_library(project_id, library_id, body, actor=principal.actor)


@router.post(
    "/content-libraries/{library_id}/items/{item_id}/import",
    response_model=LibraryImportResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def import_content_library_item(
    project_id: UUID,
    library_id: UUID,
    item_id: UUID,
    body: LibraryImportRequest,
    principal: Annotated[Principal, Depends(require_project_capability("image.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> LibraryImportResult:
    """
    Publish a Content Library entry into the project READY images or ISO library.

    :param project_id: owning project UUID.
    :param library_id: library UUID.
    :param item_id: catalog item UUID.
    :param body: import options and target name override.
    :param principal: authenticated caller holding ``image.manage``.
    :param libraries: content library service.
    """
    return await libraries.import_item(
        LibraryItemRef(project_id, library_id, item_id),
        body,
        attribution=ResourceAttribution(principal.actor, principal.user_id),
    )


@router.get(
    "/customization-specs",
    response_model=list[CustomizationSpecView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_customization_specs(
    project_id: UUID,
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> list[CustomizationSpecView]:
    """
    List reusable OS Customization Specifications in ``project_id``.

    :param project_id: owning project UUID.
    :param libraries: content library service.
    :return: The list of reusable OS Customization Specifications in ``project_id``.
    """
    return await libraries.list_specs(project_id)


@router.post(
    "/customization-specs",
    response_model=CustomizationSpecView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_customization_spec(
    project_id: UUID,
    body: CustomizationSpecCreate,
    principal: Annotated[Principal, Depends(require_project_capability("template.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> CustomizationSpecView:
    """
    Create a reusable guest OS Customization Specification; requires ``template.manage``.

    :param project_id: owning project UUID.
    :param body: hostname template, SSH keys, timezone, DNS, and network settings.
    :param principal: authenticated caller holding ``template.manage``.
    :param libraries: content library service.
    """
    return await libraries.create_spec(project_id, body, actor=principal.actor)


@router.patch(
    "/customization-specs/{spec_id}",
    response_model=CustomizationSpecView,
    dependencies=[Depends(require_csrf)],
)
async def update_customization_spec(
    project_id: UUID,
    spec_id: UUID,
    body: CustomizationSpecUpdate,
    principal: Annotated[Principal, Depends(require_project_capability("template.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> CustomizationSpecView:
    """
    Update a saved OS Customization Specification; requires ``template.manage``.

    :param project_id: owning project UUID.
    :param spec_id: customization specification UUID.
    :param body: fields to update.
    :param principal: authenticated caller holding ``template.manage``.
    :param libraries: content library service.
    """
    return await libraries.update_spec(project_id, spec_id, body, actor=principal.actor)


@router.delete(
    "/customization-specs/{spec_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_customization_spec(
    project_id: UUID,
    spec_id: UUID,
    principal: Annotated[Principal, Depends(require_project_capability("template.manage"))],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> None:
    """
    Delete an OS Customization Specification; requires ``template.manage``.

    :param project_id: owning project UUID.
    :param spec_id: customization specification UUID.
    :param principal: authenticated caller holding ``template.manage``.
    :param libraries: content library service.
    """
    await libraries.delete_spec(project_id, spec_id, actor=principal.actor)


@router.post(
    "/customization-specs/{spec_id}/preview",
    response_model=CustomizationRenderPreview,
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def preview_customization_spec(
    project_id: UUID,
    spec_id: UUID,
    libraries: Annotated[LibraryService, Depends(get_library_service)],
    body: CustomizationRenderRequest | None = None,
) -> CustomizationRenderPreview:
    """
    Preview the typed ``CloudInitSpec`` rendered for a sample VM name.

    :param project_id: owning project UUID.
    :param spec_id: customization specification UUID.
    :param libraries: content library service.
    :param body: sample VM name payload.
    """
    vm_name = body.vm_name if body is not None else "web-01"
    rendered = await libraries.render_for_vm(project_id, spec_id, vm_name)
    return CustomizationRenderPreview(spec_id=spec_id, vm_name=vm_name, cloud_init=rendered)
