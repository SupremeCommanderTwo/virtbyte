"""
Online VM operations HTTP routes (Slice 19): CPU/memory hot-plug, disk/NIC hot-plug, disk resize, clone.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_online_ops_service,
    get_request_id,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.online_ops import (
    DiskResizeRequest,
    HotPlugCpuMemRequest,
    HotPlugDiskAttachRequest,
    HotPlugDiskDetachRequest,
    HotPlugNicAttachRequest,
    HotPlugNicDetachRequest,
    VmCloneRequest,
)
from virtbyte_backend.services.online_ops import OnlineOpsService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}/vms/{vm_id}", tags=["online-ops"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.post("/hot-plug/cpu-memory", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def hot_plug_cpu_memory(
    project_id: UUID,
    vm_id: UUID,
    body: HotPlugCpuMemRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.configure", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Hot-plug vCPUs and/or guest memory on a running VM.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: desired vCPUs and/or memory and generation.
    :param principal: authenticated caller authorized to configure the VM.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.hot_plug_cpu_mem(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/hot-plug/disks/attach", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def attach_disk(
    project_id: UUID,
    vm_id: UUID,
    body: HotPlugDiskAttachRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Attach a retained or newly provisioned data disk to a VM.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: retained disk id or new size and generation.
    :param principal: authenticated caller authorized to manage VM disks.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.attach_disk(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/hot-plug/disks/detach", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def detach_disk(
    project_id: UUID,
    vm_id: UUID,
    body: HotPlugDiskDetachRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Detach a non-root data disk from a VM.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: disk id and expected generation.
    :param principal: authenticated caller authorized to manage VM disks.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.detach_disk(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/hot-plug/nics/attach", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def attach_nic(
    project_id: UUID,
    vm_id: UUID,
    body: HotPlugNicAttachRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.configure", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Hot-plug an extra NIC onto a VM.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: NIC profile options and generation.
    :param principal: authenticated caller authorized to configure the VM.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.attach_nic(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/hot-plug/nics/detach", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def detach_nic(
    project_id: UUID,
    vm_id: UUID,
    body: HotPlugNicDetachRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.configure", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Detach an extra NIC from a VM.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: NIC slot and expected generation.
    :param principal: authenticated caller authorized to configure the VM.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.detach_nic(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/disks/resize", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def resize_disk(
    project_id: UUID,
    vm_id: UUID,
    body: DiskResizeRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("disk.manage", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Grow an owned VM disk online or offline.

    :param project_id: owning project id.
    :param vm_id: target VM id.
    :param body: disk id, new capacity in GiB and expected generation.
    :param principal: authenticated caller authorized to manage VM disks.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.resize_disk(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/clone", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def clone_vm(
    project_id: UUID,
    vm_id: UUID,
    body: VmCloneRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.provision", missing_as_forbidden=True))],
    online: Annotated[OnlineOpsService, Depends(get_online_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Clone a managed VM into a new VM (full copy or qcow2 linked clone).

    :param project_id: owning project id.
    :param vm_id: source VM id.
    :param body: clone target parameters and expected generation.
    :param principal: authenticated caller authorized to clone the VM.
    :param online: online operations service.
    :param request_id: request correlation id.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await online.clone_vm(
        VmRef(project_id, vm_id),
        body,
        context=OperationContext(principal.actor, request_id, key),
        owner_user_id=principal.user_id,
    )
    wake(accepted)
    return accepted
