"""
HTTP routes for storage policy compliance, host source discovery, live Storage vMotion, QoS, and space reclamation.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_disk_control_service,
    get_engine_wake,
    get_project_service,
    get_request_id,
    get_storage_ops_service,
    platform_admin,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.provisioning import DiskView
from virtbyte_backend.schemas.storage_clusters import (
    DiskLiveMoveRequest,
    DiskQosUpdateRequest,
    DiskReclaimRequest,
    StorageComplianceSummary,
    StorageSourceDiscoverRequest,
)
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.storage_ops import DiskControlService, StorageOpsService
from virtbyte_backend.services.storage_ops.disk_move import DiskMoveInput
from virtbyte_contracts.storage import DiskReclaimResult, StorageSourceEntry

__all__ = ["project_disk_ops_router", "storage_compliance_router"]

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]

storage_compliance_router = APIRouter(prefix="/api/v1/storage", tags=["storage"])
project_disk_ops_router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["storage"])


@storage_compliance_router.get("/policies/compliance", response_model=StorageComplianceSummary)
async def scan_storage_policy_compliance(
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    disk_ctrl: Annotated[DiskControlService, Depends(get_disk_control_service)],
    project_id: UUID | None = None,
) -> StorageComplianceSummary:
    """
    Check virtual disk alignment against assigned ``StoragePolicy`` rules.

    :param principal: authenticated caller.
    :param projects: project RBAC helper.
    :param disk_ctrl: disk control & compliance service.
    :param project_id: optional project filter (admins may scan globally).
    """
    if project_id is not None:
        await projects.require_capability(principal, project_id, "storage.view")
    elif not principal.platform_admin:
        return StorageComplianceSummary(total_checked=0, compliant_count=0, drifted_count=0, items=[])

    return await disk_ctrl.scan_policy_compliance(project_id=project_id)


@storage_compliance_router.post(
    "/sources/discover",
    response_model=list[StorageSourceEntry],
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def discover_storage_sources(
    body: StorageSourceDiscoverRequest,
    disk_ctrl: Annotated[DiskControlService, Depends(get_disk_control_service)],
) -> list[StorageSourceEntry]:
    """
    Discover NFS exports, iSCSI IQNs, or LVM volume groups on a managed node; platform admins only.

    :param body: node ID and storage backend type.
    :param disk_ctrl: disk control service.
    """
    return await disk_ctrl.discover_sources(body)


@project_disk_ops_router.post(
    "/vms/{vm_id}/disks/{disk_id}/live-move",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def live_move_vm_disk(
    project_id: UUID,
    vm_id: UUID,
    disk_id: UUID,
    body: DiskLiveMoveRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Migrate an owned VM disk between same-node pools without shutting down the VM (Storage vMotion).

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param disk_id: virtual disk UUID.
    :param body: destination pool ID and expected VM generation.
    :param principal: authenticated caller holding ``disk.manage``.
    :param storage: storage operations service.
    :param request_id: HTTP request correlation ID.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    :return: The accepted task, including its replay status.
    """
    accepted = await storage.move_disk(
        VmRef(project_id, vm_id),
        disk_id,
        body=DiskMoveInput(body.target_pool_id, body.expected_generation, live=True),
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


@project_disk_ops_router.put(
    "/vms/{vm_id}/disks/{disk_id}/qos",
    response_model=DiskView,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
)
async def update_vm_disk_qos(
    project_id: UUID,
    vm_id: UUID,
    disk_id: UUID,
    body: DiskQosUpdateRequest,
    disk_ctrl: Annotated[DiskControlService, Depends(get_disk_control_service)],
) -> DiskView:
    """
    Set per-disk IOPS/bandwidth QoS caps and optional storage policy binding; requires ``disk.manage``.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param disk_id: virtual disk UUID.
    :param body: desired QoS caps and storage policy ID.
    :param disk_ctrl: disk control service.
    """
    return await disk_ctrl.update_disk_qos(project_id, vm_id, disk_id, body)


@project_disk_ops_router.post(
    "/vms/{vm_id}/disks/{disk_id}/reclaim",
    response_model=DiskReclaimResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
)
async def reclaim_vm_disk_space(
    project_id: UUID,
    vm_id: UUID,
    disk_id: UUID,
    body: DiskReclaimRequest,
    disk_ctrl: Annotated[DiskControlService, Depends(get_disk_control_service)],
) -> DiskReclaimResult:
    """
    Trigger TRIM/UNMAP filesystem space reclamation on a running VM disk; requires ``disk.manage``.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param disk_id: virtual disk UUID.
    :param body: optional mount point and minimum block threshold.
    :param disk_ctrl: disk control service.
    """
    return await disk_ctrl.reclaim_disk(project_id, vm_id, disk_id, body)
