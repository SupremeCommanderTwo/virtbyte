"""
The provisioning HTTP API: place a VM, list disks and inspect attachable retained disks.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_library_service,
    get_project_service,
    get_provisioning_service,
    get_request_id,
    get_template_service,
    require_csrf,
    require_project_capability,
    require_project_permission,
    require_resource_permission,
)
from virtbyte_backend.domain.list_queries import AttachableDiskQuery, DiskQuery
from virtbyte_backend.domain.operation_context import CreationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.schemas.placement_capacity import PlacementCapacityView, PlacementPreflightResponse
from virtbyte_backend.schemas.provisioning import (
    CandidatePair,
    DiskPage,
    DiskView,
    PlacementPreflightRequest,
    ProvisionRequest,
    ScheduleRequest,
)
from virtbyte_backend.services.libraries import LibraryService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.templates import TemplateService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["provisioning"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.post("/provision", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def provision(
    project_id: UUID,
    body: ProvisionRequest,
    principal: Annotated[Principal, Depends(require_project_capability("vm.provision"))],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
    templates: Annotated[TemplateService, Depends(get_template_service)],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> TaskAccepted:
    """
    Queue a stopped VM on the named pool and network.

    :param project_id: the project that will own the VM.
    :param body: the VM and its placement.
    :param principal: authenticated caller holding ``vm.provision``.
    :param provisioning: the provisioning service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :param templates: the template service.
    :param libraries: content library service resolving optional customization specs.
    :return: The accepted task, including its replay status.
    """
    template = await templates.template_if_named(project_id, body.template_id)
    cloud_init = None
    if body.customization_spec_id is not None:
        cloud_init = await libraries.render_for_vm(project_id, body.customization_spec_id, body.name)

    pair = CandidatePair(storage_pool_id=body.storage_pool_id, network_id=body.network_id)

    accepted = await provisioning.provision(
        project_id,
        body.new_vm(template, cloud_init=cloud_init),
        pair,
        context=CreationContext(principal.actor, request_id, key, principal.user_id),
    )
    wake(accepted)
    return accepted


@router.post("/schedule", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def schedule(
    project_id: UUID,
    body: ScheduleRequest,
    principal: Annotated[Principal, Depends(require_project_capability("vm.provision"))],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
    templates: Annotated[TemplateService, Depends(get_template_service)],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> TaskAccepted:
    """
    Queue a stopped VM on the best acceptable pair.

    :param project_id: the project that will own the VM.
    :param body: the VM and its candidate pairs.
    :param principal: authenticated caller holding ``vm.provision``.
    :param provisioning: the provisioning service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :param templates: the template service.
    :param libraries: content library service resolving optional customization specs.
    :return: The accepted task, including its replay status.
    """
    template = await templates.template_if_named(project_id, body.template_id)
    cloud_init = None
    if body.customization_spec_id is not None:
        cloud_init = await libraries.render_for_vm(project_id, body.customization_spec_id, body.name)

    pairs = body.candidates

    accepted = await provisioning.schedule(
        project_id,
        body.new_vm(template, cloud_init=cloud_init),
        pairs,
        context=CreationContext(principal.actor, request_id, key, principal.user_id),
    )
    wake(accepted)
    return accepted


@router.get("/placement/capacity", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def placement_capacity(
    project_id: UUID,
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
) -> PlacementCapacityView:
    """
    Return current host, pool, and network capacity headroom for pre-save UI validation.

    :param project_id: project UUID context.
    :param provisioning: provisioning facade service.
    :return: Current host, pool, and network capacity headroom for pre-save UI validation.
    """
    return await provisioning.placement_capacity(project_id)


@router.post("/placement/preflight", dependencies=[Depends(require_csrf)])
async def placement_preflight(
    project_id: UUID,
    body: PlacementPreflightRequest,
    principal: Annotated[Principal, Depends(require_project_capability("vm.provision"))],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    templates: Annotated[TemplateService, Depends(get_template_service)],
    libraries: Annotated[LibraryService, Depends(get_library_service)],
) -> PlacementPreflightResponse:
    """
    Validate provisioning placement, quotas, and disk constraints before queueing a save task.

    :param project_id: target project UUID.
    :param body: candidate VM spec and placement pairs.
    :param principal: signed-in caller holding ``vm.provision``.
    :param provisioning: provisioning facade service.
    :param templates: template lookup service.
    :param libraries: content library service resolving optional customization specs.
    """
    template = await templates.template_if_named(project_id, body.template_id)
    cloud_init = None
    if body.customization_spec_id is not None:
        cloud_init = await libraries.render_for_vm(project_id, body.customization_spec_id, body.name)

    return await provisioning.preflight(
        project_id,
        body.new_vm(template, cloud_init=cloud_init),
        body.candidates,
        owner_user_id=principal.user_id,
    )


@router.get("/disks")
async def list_disks(
    page: Annotated[ForwardPageParams, Depends()],
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> DiskPage:
    """
    List the project's virtual disks.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param principal: authorized project viewer.
    :param provisioning: the provisioning service.
    :param projects: the project service.
    :return: The project's virtual disks.
    """
    shared_disks = await projects.visible_resource_ids(principal, project_id, "disk")
    shared_vms = await projects.visible_resource_ids(principal, project_id, "vm")
    visible_user_id = principal.user_id if shared_disks is not None else None

    return await provisioning.list_disks(
        project_id,
        DiskQuery(
            after=page.after,
            limit=page.limit,
            visible_to_user_id=visible_user_id,
            shared_disk_ids=shared_disks,
            shared_vm_ids=shared_vms,
        ),
    )


@router.get("/attachable-disks")
async def list_attachable_disks(
    page: Annotated[ForwardPageParams, Depends()],
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    search: str | None = Query(default=None, max_length=128),
    node_id: UUID | None = None,
    storage_pool_id: UUID | None = None,
) -> DiskPage:
    """
    List retained platform disks eligible to be attached to another VM.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param principal: authorized project viewer.
    :param provisioning: the provisioning service.
    :param projects: the project service.
    :param search: optional literal text filter over volume name, disk id or origin VM id.
    :param node_id: optional filter to disks on a specific node.
    :param storage_pool_id: optional filter to disks on a specific storage pool.
    :return: A page of retained platform disks eligible to be attached to another VM.
    """
    shared_disks = await projects.visible_resource_ids(principal, project_id, "disk")
    visible_user_id = principal.user_id if shared_disks is not None else None
    return await provisioning.list_attachable_disks(
        project_id,
        AttachableDiskQuery(
            search=search,
            node_id=node_id,
            pool_id=storage_pool_id,
            after=page.after,
            limit=page.limit,
            visible_to_user_id=visible_user_id,
            shared_disk_ids=shared_disks,
        ),
    )


@router.get(
    "/disks/{disk_id}",
    dependencies=[Depends(require_resource_permission("disk", "disk_id", "vm.view"))],
)
async def get_disk(
    project_id: UUID,
    disk_id: UUID,
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
) -> DiskView:
    """
    Return one disk's metadata, active attachment and retention fence/receipt state.

    :param project_id: the project.
    :param disk_id: the disk.
    :param provisioning: the provisioning service.
    :return: One disk's metadata, active attachment and retention fence/receipt state.
    """
    return await provisioning.get_disk(project_id, disk_id)
