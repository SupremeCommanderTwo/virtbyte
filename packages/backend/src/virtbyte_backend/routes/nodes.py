"""
The nodes and operator recovery HTTP API; platform admins only.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_node_service,
    get_request_id,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.dependencies.services.recovery import get_operator_tasks
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.compute import TaskAccepted, TaskPage, TaskView
from virtbyte_backend.schemas.nodes import (
    MaintenanceRequest,
    NodeDetail,
    NodePage,
    NodeRegisterRequest,
    OperatorTaskActionRequest,
    ReplaceCertificateRequest,
)
from virtbyte_backend.schemas.pagination import BackwardPageParams, ForwardPageParams
from virtbyte_backend.services.compute.operator_tasks import OperatorTaskCoordinator
from virtbyte_backend.services.nodes import NodeService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/nodes", tags=["nodes"])
type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("", dependencies=[Depends(platform_admin)])
async def list_nodes(
    page: Annotated[ForwardPageParams, Depends()],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    cluster_id: UUID | None = None,
) -> NodePage:
    """
    List nodes a page at a time, optionally of one cluster.

    :param page: cursor and requested page size.
    :param nodes: the node service.
    :param cluster_id: only this cluster's nodes.
    :return: A page of nodes matching the optional cluster filter.
    """
    return await nodes.list_nodes(cluster_id=cluster_id, page=page)


@router.post("/register", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def register_node(
    body: NodeRegisterRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> NodeDetail:
    """
    Manually register a host with an operator-provisioned mTLS certificate and HTTPS URL.

    :param body: cluster id, name, agent endpoint and PEM or SHA-256 fingerprint.
    :param principal: the platform admin acting.
    :param nodes: the node service.
    :param request_id: correlates the audit event with this request.
    :return: The node detail with its available observations.
    """
    created = await nodes.register(body, audit=AuditContext(principal.actor, request_id))
    return await nodes.get_node(created.id)


@router.get("/tasks/held", dependencies=[Depends(platform_admin)])
async def list_held_tasks(
    page: Annotated[BackwardPageParams, Depends()],
    recovery: Annotated[OperatorTaskCoordinator, Depends(get_operator_tasks)],
) -> TaskPage:
    """
    List durable tasks held for operator intervention across all projects.

    :param page: cursor and requested page size.
    :param recovery: held task coordinator.
    :return: A page of durable tasks held for operator intervention across all projects.
    """
    return await recovery.list_held_tasks(page=page)


@router.post("/tasks/{task_id}/retry", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def retry_held_task_operator(
    task_id: UUID,
    body: OperatorTaskActionRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    recovery: Annotated[OperatorTaskCoordinator, Depends(get_operator_tasks)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Retry a held start or shutdown task without needing its project id; platform admins only.

    :param task_id: the held task id.
    :param body: operator rationale.
    :param principal: acting platform admin.
    :param recovery: held task coordinator.
    :param request_id: request correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes the task engine after response.
    :return: The accepted task, including its replay status.
    """
    accepted = await recovery.operator_retry_task(
        task_id,
        reason=body.reason,
        context=OperationContext(principal.actor, request_id, key),
        actor_user_id=principal.user_id,
    )
    wake(accepted)
    return accepted


@router.post("/tasks/{task_id}/fail", dependencies=[Depends(require_csrf)])
async def fail_held_task_operator(
    task_id: UUID,
    body: OperatorTaskActionRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    recovery: Annotated[OperatorTaskCoordinator, Depends(get_operator_tasks)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> TaskView:
    """
    Retire an unrecoverable held task as FAILED to unblock the VM; platform admins only.

    :param task_id: the held task id.
    :param body: operator explanation.
    :param principal: acting platform admin.
    :param recovery: held task coordinator.
    :param request_id: request correlation id.
    """
    return await recovery.fail_held_task(
        task_id, audit=AuditContext(principal.actor, request_id), reason=body.reason, actor_user_id=principal.user_id
    )


@router.get("/{node_id}", dependencies=[Depends(platform_admin)])
async def get_node(
    node_id: UUID,
    nodes: Annotated[NodeService, Depends(get_node_service)],
) -> NodeDetail:
    """
    Return one node with its last observations.

    :param node_id: the node.
    :param nodes: the node service.
    :return: One node with its last observations.
    """
    return await nodes.get_node(node_id)


@router.post("/{node_id}/maintenance", dependencies=[Depends(require_csrf)])
async def set_maintenance(
    node_id: UUID,
    body: MaintenanceRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> NodeDetail:
    """
    Record maintenance intent. This drains nothing and moves no guests.

    :param node_id: the node.
    :param body: whether to enter or leave, why, and the version the caller saw.
    :param principal: the platform admin acting.
    :param nodes: the node service.
    :param request_id: correlates the audit event with this request.
    :return: The node detail with its available observations.
    """
    await nodes.set_maintenance(node_id, body, audit=AuditContext(principal.actor, request_id))
    return await nodes.get_node(node_id)


@router.post("/{node_id}/certificate", dependencies=[Depends(require_csrf)])
async def replace_certificate(
    node_id: UUID,
    body: ReplaceCertificateRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> NodeDetail:
    """
    Rotate the pinned mTLS certificate fingerprint of an active node.

    :param node_id: the node.
    :param body: configuration version and replacement certificate PEM or SHA-256 fingerprint.
    :param principal: acting platform admin.
    :param nodes: the node service.
    :param request_id: request correlation id.
    :return: The node detail with its available observations.
    """
    await nodes.replace_certificate(node_id, body, audit=AuditContext(principal.actor, request_id))
    return await nodes.get_node(node_id)
