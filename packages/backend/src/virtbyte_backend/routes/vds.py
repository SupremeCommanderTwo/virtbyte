"""
HTTP API routes for cluster Distributed Virtual Switches (vDS), Port Groups, and host reconciliation.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    get_request_id,
    get_vds_service,
    platform_admin,
    require_csrf,
    require_inventory_visibility,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.permissions import InventoryVisibility
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.vds import (
    DistributedPortGroupCreate,
    DistributedPortGroupUpdate,
    DistributedPortGroupView,
    DistributedSwitchCreate,
    DistributedSwitchReconcileResult,
    DistributedSwitchUpdate,
    DistributedSwitchView,
)
from virtbyte_backend.services.vds import VdsService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/networking/vds", tags=["vds"])


@router.get(
    "",
    response_model=list[DistributedSwitchView],
    dependencies=[Depends(require_inventory_visibility(InventoryVisibility.NETWORK))],
)
async def list_distributed_switches(
    vds: Annotated[VdsService, Depends(get_vds_service)],
    cluster_id: UUID | None = None,
) -> list[DistributedSwitchView]:
    """
    List cluster Distributed Virtual Switches, port groups, and per-host sync state.

    :param vds: vDS application service.
    :param cluster_id: optional cluster UUID filter.
    :return: The list of cluster Distributed Virtual Switches, port groups, and per-host sync state.
    """
    return await vds.list_switches(cluster_id=cluster_id)


@router.post(
    "", response_model=DistributedSwitchView, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)]
)
async def create_distributed_switch(
    body: DistributedSwitchCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DistributedSwitchView:
    """
    Create a Distributed Virtual Switch and push it across active cluster hosts; platform admins only.

    :param body: switch creation payload.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    return await vds.create_switch(body, audit=AuditContext(principal.actor, request_id))


@router.put("/{switch_id}", response_model=DistributedSwitchView, dependencies=[Depends(require_csrf)])
async def update_distributed_switch(
    switch_id: UUID,
    body: DistributedSwitchUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DistributedSwitchView:
    """
    Update vDS MTU, bridge, uplink bond, or security policies; platform admins only.

    :param switch_id: target vDS UUID.
    :param body: fields to modify.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    return await vds.update_switch(switch_id, body, audit=AuditContext(principal.actor, request_id))


@router.delete("/{switch_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_distributed_switch(
    switch_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> None:
    """
    Remove a vDS libvirt network from reconciled cluster hosts and delete the switch; platform admins only.

    :param switch_id: target vDS UUID.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    await vds.delete_switch(switch_id, audit=AuditContext(principal.actor, request_id))


@router.post(
    "/{switch_id}/portgroups",
    response_model=DistributedPortGroupView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def add_vds_portgroup(
    switch_id: UUID,
    body: DistributedPortGroupCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DistributedPortGroupView:
    """
    Add a VLAN/QoS Port Group to ``switch_id``; platform admins only.

    :param switch_id: target vDS UUID.
    :param body: port group definition.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    return await vds.add_portgroup(switch_id, body, audit=AuditContext(principal.actor, request_id))


@router.put(
    "/{switch_id}/portgroups/{portgroup_id}",
    response_model=DistributedPortGroupView,
    dependencies=[Depends(require_csrf)],
)
async def update_vds_portgroup(
    switch_id: UUID,
    portgroup_id: UUID,
    body: DistributedPortGroupUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DistributedPortGroupView:
    """
    Update VLAN tagging or QoS shaping policies on a vDS Port Group; platform admins only.

    :param switch_id: target vDS UUID.
    :param portgroup_id: target port group UUID.
    :param body: partial port group update payload.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    return await vds.update_portgroup(switch_id, portgroup_id, body, audit=AuditContext(principal.actor, request_id))


@router.delete(
    "/{switch_id}/portgroups/{portgroup_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_vds_portgroup(
    switch_id: UUID,
    portgroup_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> None:
    """
    Remove a Port Group from ``switch_id``; platform admins only.

    :param switch_id: target vDS UUID.
    :param portgroup_id: target port group UUID.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    await vds.delete_portgroup(switch_id, portgroup_id, audit=AuditContext(principal.actor, request_id))


@router.post(
    "/{switch_id}/reconcile", response_model=DistributedSwitchReconcileResult, dependencies=[Depends(require_csrf)]
)
async def reconcile_distributed_switch(
    switch_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    vds: Annotated[VdsService, Depends(get_vds_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DistributedSwitchReconcileResult:
    """
    Reconcile the current vDS definition and all port groups across every node in its cluster; platform admins only.

    :param switch_id: target vDS UUID.
    :param principal: acting platform administrator.
    :param vds: vDS application service.
    :param request_id: HTTP request correlation ID.
    """
    return await vds.reconcile_switch(switch_id, audit=AuditContext(principal.actor, request_id))
