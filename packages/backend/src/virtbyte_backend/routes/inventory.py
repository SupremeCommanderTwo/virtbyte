"""
The VM inventory and event log over HTTP; platform admins only.
"""

from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from virtbyte_backend.dependencies import (
    get_inventory_service,
    platform_admin,
    require_inventory_visibility,
)
from virtbyte_backend.domain.events import EventKind
from virtbyte_backend.domain.list_queries import (
    DiscoveredVmQuery,
    InventoryEventQuery,
    InventoryNetworkQuery,
    InventoryPoolQuery,
)
from virtbyte_backend.domain.permissions import InventoryVisibility
from virtbyte_backend.schemas.inventory import (
    EventPage,
    NetworkPage,
    PoolPage,
    VmItem,
    VmPage,
)
from virtbyte_backend.schemas.pagination import BackwardPageParams, ForwardPageParams
from virtbyte_backend.services.inventory import InventoryService
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["events_router", "networks_router", "pools_router", "vms_router"]

MAX_SEARCH_LENGTH: Final[int] = 128

vms_router = APIRouter(prefix="/api/v1/vms", tags=["vms"])
events_router = APIRouter(prefix="/api/v1/events", tags=["events"])
networks_router = APIRouter(prefix="/api/v1/networks", tags=["networks"])
pools_router = APIRouter(prefix="/api/v1/storage/pools", tags=["storage"])


@networks_router.get("", dependencies=[Depends(require_inventory_visibility(InventoryVisibility.NETWORK))])
async def list_networks(
    page: Annotated[ForwardPageParams, Depends()],
    inventory: Annotated[InventoryService, Depends(get_inventory_service)],
    cluster_id: UUID | None = None,
    node_id: UUID | None = None,
) -> NetworkPage:
    """
    List the networks nodes reported, across clusters.

    :param page: cursor and requested page size.
    :param inventory: the inventory service.
    :param cluster_id: only this cluster's networks.
    :param node_id: only this node's networks.
    :raises HTTPException: 403 when the caller lacks network or provisioning visibility.
    :return: The networks nodes reported, across clusters.
    """
    return await inventory.list_networks(
        InventoryNetworkQuery(cluster_id=cluster_id, node_id=node_id, after=page.after, limit=page.limit)
    )


@pools_router.get("", dependencies=[Depends(require_inventory_visibility(InventoryVisibility.STORAGE_POOL))])
async def list_pools(
    page: Annotated[ForwardPageParams, Depends()],
    inventory: Annotated[InventoryService, Depends(get_inventory_service)],
    cluster_id: UUID | None = None,
    node_id: UUID | None = None,
    type: str | None = Query(None, max_length=64),  # noqa: A002 - the API's name
) -> PoolPage:
    """
    List the storage pools nodes reported, across clusters.

    :param page: cursor and requested page size.
    :param inventory: the inventory service.
    :param cluster_id: only this cluster's pools.
    :param node_id: only this node's pools.
    :param type: only pools of this libvirt type.
    :raises HTTPException: 403 when the caller lacks storage or provisioning visibility.
    :return: The storage pools nodes reported, across clusters.
    """
    return await inventory.list_pools(
        InventoryPoolQuery(cluster_id=cluster_id, node_id=node_id, pool_type=type, after=page.after, limit=page.limit)
    )


@vms_router.get("", dependencies=[Depends(platform_admin)])
async def list_vms(
    page: Annotated[ForwardPageParams, Depends()],
    inventory: Annotated[InventoryService, Depends(get_inventory_service)],
    cluster_id: UUID | None = None,
    node_id: UUID | None = None,
    state: VmRuntimeState | None = None,
    q: str | None = Query(None, max_length=MAX_SEARCH_LENGTH),
) -> VmPage:
    """
    List discovered VMs across clusters, a page at a time.

    :param page: cursor and requested page size.
    :param inventory: the inventory service.
    :param cluster_id: only VMs of this cluster.
    :param node_id: only VMs on this node.
    :param state: only VMs in this power state.
    :param q: only VMs whose name contains this text, ignoring case.
    :return: A page of discovered VMs matching the inventory filters.
    """
    return await inventory.list_vms(
        DiscoveredVmQuery(
            cluster_id=cluster_id, node_id=node_id, state=state, name_contains=q, after=page.after, limit=page.limit
        )
    )


@vms_router.get("/{vm_id}", dependencies=[Depends(platform_admin)])
async def get_vm(
    vm_id: UUID,
    inventory: Annotated[InventoryService, Depends(get_inventory_service)],
) -> VmItem:
    """
    Return one discovered VM.

    :param vm_id: the inventory id of the VM.
    :param inventory: the inventory service.
    :raises HTTPException: 404 if it does not exist.
    :return: One discovered VM.
    """
    return await inventory.get_vm(vm_id)


@events_router.get("", dependencies=[Depends(platform_admin)])
async def list_events(
    page: Annotated[BackwardPageParams, Depends()],
    inventory: Annotated[InventoryService, Depends(get_inventory_service)],
    cluster_id: UUID | None = None,
    node_id: UUID | None = None,
    kind: EventKind | None = None,
) -> EventPage:
    """
    List infrastructure events, newest first.

    :param page: cursor and requested page size.
    :param inventory: the inventory service.
    :param cluster_id: only this cluster's events.
    :param node_id: only this node's events.
    :param kind: only events of this kind.
    :return: A page of infrastructure events, newest first.
    """
    return await inventory.list_events(
        InventoryEventQuery(cluster_id=cluster_id, node_id=node_id, kind=kind, before=page.before, limit=page.limit)
    )
