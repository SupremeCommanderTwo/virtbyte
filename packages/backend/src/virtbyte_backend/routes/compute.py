"""
The project-scoped compute API: managed VMs, actions, tasks and events.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_compute_service,
    get_engine_wake,
    get_project_service,
    get_reconciliation_service,
    get_request_id,
    platform_admin,
    require_csrf,
    require_project_permission,
    require_vm_permission,
)
from virtbyte_backend.dependencies.services.recovery import get_operator_tasks
from virtbyte_backend.domain.list_queries import ManagedVmQuery
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.domain.task_intent import PowerAction
from virtbyte_backend.domain.task_request import TaskRef
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import ProjectForbiddenError
from virtbyte_backend.schemas.compute import (
    ActionRequest,
    AdoptRequest,
    ComputeEventPage,
    ManagedVmPage,
    ManagedVmView,
    ReconcileRequest,
    RetryRequest,
    TaskAccepted,
    TaskPage,
    TaskView,
    UsageView,
)
from virtbyte_backend.schemas.pagination import BackwardPageParams, ForwardPageParams
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.compute.operator_tasks import OperatorTaskCoordinator
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.reconciliation import ReconciliationService
from virtbyte_contracts.commands import CommandKind

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["compute"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("/usage", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def get_usage(
    project_id: UUID,
    compute: Annotated[ComputeService, Depends(get_compute_service)],
) -> UsageView:
    """
    Return the project's reservations next to its limits.

    :param project_id: the project.
    :param compute: the compute service.
    :return: The project's reservations next to its limits.
    """
    return await compute.usage(project_id)


@router.get("/vms")
async def list_vms(
    page: Annotated[ForwardPageParams, Depends()],
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    compute: Annotated[ComputeService, Depends(get_compute_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    include_deleted: bool = False,
) -> ManagedVmPage:
    """
    List the project's managed VMs.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param principal: authorized project viewer.
    :param compute: the compute service.
    :param include_deleted: also list tombstones of deleted VMs.
    :param projects: the project service.
    :return: The project's managed VMs.
    """
    shared_vm_ids = await projects.visible_resource_ids(principal, project_id, "vm")
    visible_user_id = principal.user_id if shared_vm_ids is not None else None
    return await compute.list_vms(
        project_id,
        ManagedVmQuery(
            after=page.after,
            limit=page.limit,
            include_deleted=include_deleted,
            visible_to_user_id=visible_user_id,
            shared_vm_ids=shared_vm_ids,
        ),
    )


@router.get("/vms/{vm_id}", dependencies=[Depends(require_vm_permission("vm.view"))])
async def get_vm(
    project_id: UUID,
    vm_id: UUID,
    compute: Annotated[ComputeService, Depends(get_compute_service)],
) -> ManagedVmView:
    """
    Return one managed VM.

    :param project_id: the project.
    :param vm_id: the VM.
    :param compute: the compute service.
    :return: One managed VM.
    """
    return await compute.get_vm(project_id, vm_id)


@router.post("/vms", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def adopt_vm(
    project_id: UUID,
    body: AdoptRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    compute: Annotated[ComputeService, Depends(get_compute_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Adopt a discovered guest into the project; platform admins only.

    Adoption changes no guest power. The agent verifies and binds the guest as a task.

    :param project_id: the project that will own the VM.
    :param body: the node and the guest.
    :param principal: the caller, who must be a platform admin.
    :param compute: the compute service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :raises HTTPException: 403 unless the caller is a platform admin.
    :return: The accepted task, including its replay status.
    """
    accepted = await compute.adopt(
        project_id,
        body=body,
        context=OperationContext(principal.actor, request_id, key),
        owner_user_id=principal.user_id,
    )
    wake(accepted)
    return accepted


@router.post("/vms/{vm_id}/actions", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def request_action(
    project_id: UUID,
    vm_id: UUID,
    body: ActionRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.operate"))],
    compute: Annotated[ComputeService, Depends(get_compute_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Queue a start or graceful shutdown. The response records intent only.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the operation and the generation the caller saw.
    :param principal: authenticated caller authorized to operate the VM.
    :param compute: the compute service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    if body.browser_media_session_id is not None and not principal.platform_admin:
        raise ProjectForbiddenError("browser ISO requires platform administrator access")

    accepted = await compute.request_action(
        VmRef(project_id, vm_id),
        PowerAction(
            CommandKind(body.operation.value),
            body.expected_generation,
            browser_media_session_id=body.browser_media_session_id,
        ),
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


@router.post("/vms/{vm_id}/reconcile", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def reconcile_vm(
    project_id: UUID,
    vm_id: UUID,
    body: ReconcileRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    reconciliation: Annotated[ReconciliationService, Depends(get_reconciliation_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Queue a bounded repair task to resolve observed VM drift; platform admins only.

    :param project_id: project owning the VM.
    :param vm_id: the drifted VM.
    :param body: generation the caller saw.
    :param principal: caller, who must be a platform admin.
    :param reconciliation: reconciliation service.
    :param request_id: request correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await reconciliation.repair_vm(
        project_id,
        vm_id,
        expected_generation=body.expected_generation,
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


@router.get("/tasks", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def list_tasks(
    page: Annotated[BackwardPageParams, Depends()],
    project_id: UUID,
    compute: Annotated[ComputeService, Depends(get_compute_service)],
) -> TaskPage:
    """
    List the project's tasks, newest first.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param compute: the compute service.
    :return: The project's tasks, newest first.
    """
    return await compute.list_tasks(project_id, page=page)


@router.get("/tasks/{task_id}", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def get_task(
    project_id: UUID,
    task_id: UUID,
    compute: Annotated[ComputeService, Depends(get_compute_service)],
) -> TaskView:
    """
    Return one task.

    :param project_id: the project.
    :param task_id: the task.
    :param compute: the compute service.
    :return: One task.
    """
    return await compute.get_task(project_id, task_id)


@router.post("/tasks/{task_id}/retry", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def retry_task(
    project_id: UUID,
    task_id: UUID,
    body: RetryRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    recovery: Annotated[OperatorTaskCoordinator, Depends(get_operator_tasks)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Repeat a held start or shutdown after the cause was repaired; admins only.

    :param project_id: the project.
    :param task_id: the held task.
    :param body: the generation the administrator saw and why retrying is safe.
    :param principal: the caller, who must be a platform admin.
    :param recovery: held task coordinator.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :raises HTTPException: 403 unless the caller is a platform admin.
    :return: The accepted task, including its replay status.
    """
    accepted = await recovery.retry_held_task(
        TaskRef(project_id, task_id),
        body=body,
        context=OperationContext(principal.actor, request_id, key),
        actor_user_id=principal.user_id,
    )
    wake(accepted)
    return accepted


@router.get("/events", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def list_events(
    page: Annotated[BackwardPageParams, Depends()],
    project_id: UUID,
    compute: Annotated[ComputeService, Depends(get_compute_service)],
) -> ComputeEventPage:
    """
    List the project's compute events, newest first.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param compute: the compute service.
    :return: The project's compute events, newest first.
    """
    return await compute.list_events(project_id, page=page)
