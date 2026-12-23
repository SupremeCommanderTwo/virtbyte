"""
Virtual networking, IPAM allocations, floating IPs and project security groups API.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_networking_service,
    get_project_service,
    platform_admin,
    require_csrf,
    require_project_capability,
    require_project_permission,
    require_resource_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.networking import (
    FloatingIpBindRequest,
    HostBondCreate,
    HostBondView,
    IpAllocationView,
    ProjectIpAllocationRequest,
    SecurityGroupCreate,
    SecurityGroupView,
    VirtualNetworkCreate,
    VirtualNetworkView,
)
from virtbyte_backend.services.networking import NetworkingService
from virtbyte_backend.services.projects import ProjectService

__all__ = ["networks_router", "project_networking_router"]

networks_router = APIRouter(prefix="/api/v1/networking", tags=["networking"])
project_networking_router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["networking"])


@networks_router.get("/networks", dependencies=[Depends(current_principal)])
async def list_virtual_networks(
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
    node_id: UUID | None = None,
) -> list[VirtualNetworkView]:
    """
    List control-plane virtual networks across hosts or on one host.

    :param networking: networking service.
    :param node_id: optional host node filter.
    :return: The list of control-plane virtual networks across hosts or on one host.
    """
    return await networking.list_networks(node_id=node_id)


@networks_router.post(
    "/networks",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(platform_admin), Depends(require_csrf)],
)
async def create_virtual_network(
    body: VirtualNetworkCreate,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> VirtualNetworkView:
    """
    Define and start a libvirt virtual network, bridge or VLAN on a host; platform admins only.

    :param body: network configuration.
    :param networking: networking service.
    """
    return await networking.create_network(body)


@networks_router.delete(
    "/networks/{network_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(platform_admin), Depends(require_csrf)],
)
async def delete_virtual_network(
    network_id: UUID,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> None:
    """
    Destroy and remove a libvirt virtual network; platform admins only.

    :param network_id: virtual network UUID.
    :param networking: networking service.
    """
    await networking.delete_network(network_id)


@networks_router.get("/bonds", dependencies=[Depends(current_principal)])
async def list_host_bonds(
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
    node_id: UUID | None = None,
) -> list[HostBondView]:
    """
    List managed Linux link bond interfaces across hosts or on one host.

    :param networking: networking service.
    :param node_id: optional host node UUID filter.
    :return: The list of managed Linux link bond interfaces across hosts or on one host.
    """
    return await networking.list_bonds(node_id=node_id)


@networks_router.post(
    "/bonds",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(platform_admin), Depends(require_csrf)],
)
async def create_host_bond(
    body: HostBondCreate,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> HostBondView:
    """
    Define and activate a Linux link bond interface on a host; platform admins only.

    :param body: host bond mode, members and addressing.
    :param networking: networking service.
    """
    return await networking.create_bond(body)


@networks_router.delete(
    "/bonds/{bond_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(platform_admin), Depends(require_csrf)],
)
async def delete_host_bond(
    bond_id: UUID,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> None:
    """
    Destroy and remove a host link bond interface; platform admins only.

    :param bond_id: host bond UUID.
    :param networking: networking service.
    """
    await networking.delete_bond(bond_id)


@project_networking_router.get("/ip-allocations")
async def list_ip_allocations(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    virtual_network_id: UUID | None = None,
) -> list[IpAllocationView]:
    """
    List IPAM leases and floating IPs owned by ``project_id``.

    :param project_id: project UUID.
    :param principal: authorized project viewer.
    :param networking: networking service.
    :param projects: project authorization checker.
    :param virtual_network_id: optional network UUID filter.
    :return: The list of iPAM leases and floating IPs owned by ``project_id``.
    """
    shared_ids = await projects.visible_resource_ids(principal, project_id, "ip_allocation")
    visible_user_id = principal.user_id if shared_ids is not None else None
    return await networking.list_allocations(
        network_id=virtual_network_id,
        project_id=project_id,
        visible_to_user_id=visible_user_id,
        shared_ids=shared_ids,
    )


@project_networking_router.post(
    "/ip-allocations",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_ip_allocation(
    project_id: UUID,
    body: ProjectIpAllocationRequest,
    principal: Annotated[Principal, Depends(require_project_capability("network.manage"))],
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> IpAllocationView:
    """
    Reserve a static IPAM address or allocate a floating IP for ``project_id``.

    :param project_id: project UUID.
    :param body: network target, optional requested IP and floating flag.
    :param principal: authenticated caller holding ``network.manage``.
    :param networking: networking service.
    """
    return await networking.allocate_ip(
        body.virtual_network_id, body=body, project_id=project_id, owner_user_id=principal.user_id
    )


@project_networking_router.post(
    "/ip-allocations/{allocation_id}/floating",
    dependencies=[
        Depends(require_csrf),
        Depends(require_resource_permission("ip_allocation", "allocation_id", "network.manage")),
    ],
)
async def bind_floating_ip(
    project_id: UUID,
    allocation_id: UUID,
    body: FloatingIpBindRequest,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> IpAllocationView:
    """
    Attach or detach a floating IP within ``project_id`` to a VM.

    :param project_id: project UUID.
    :param allocation_id: floating IP allocation UUID.
    :param body: target VM UUID or ``None`` to unassign.
    :param networking: networking service.
    """
    return await networking.bind_floating_ip(project_id, allocation_id, vm_id=body.vm_id)


@project_networking_router.delete(
    "/ip-allocations/{allocation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[
        Depends(require_csrf),
        Depends(require_resource_permission("ip_allocation", "allocation_id", "network.manage")),
    ],
)
async def release_ip_allocation(
    project_id: UUID,
    allocation_id: UUID,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> None:
    """
    Release an IPAM lease or floating IP belonging to ``project_id``.

    :param project_id: project UUID.
    :param allocation_id: allocation UUID.
    :param networking: networking service.
    """
    await networking.release_ip(project_id, allocation_id)


@project_networking_router.get("/security-groups")
async def list_security_groups(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> list[SecurityGroupView]:
    """
    List security groups belonging to ``project_id``.

    :param project_id: project UUID.
    :param principal: authorized project viewer.
    :param networking: networking service.
    :param projects: project authorization checker.
    :return: The list of security groups belonging to ``project_id``.
    """
    shared_ids = await projects.visible_resource_ids(principal, project_id, "security_group")
    visible_user_id = principal.user_id if shared_ids is not None else None
    return await networking.list_security_groups(
        project_id,
        visible_to_user_id=visible_user_id,
        shared_ids=shared_ids,
    )


@project_networking_router.post(
    "/security-groups",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_security_group(
    project_id: UUID,
    body: SecurityGroupCreate,
    principal: Annotated[Principal, Depends(require_project_capability("security_group.manage"))],
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> SecurityGroupView:
    """
    Create a security group with typed firewall rules in ``project_id``.

    :param project_id: project UUID.
    :param body: group name and rules.
    :param principal: authenticated caller holding ``security_group.manage``.
    :param networking: networking service.
    """
    return await networking.create_security_group(project_id, body=body, owner_user_id=principal.user_id)


@project_networking_router.delete(
    "/security-groups/{group_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[
        Depends(require_csrf),
        Depends(require_resource_permission("security_group", "group_id", "security_group.manage")),
    ],
)
async def delete_security_group(
    project_id: UUID,
    group_id: UUID,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> None:
    """
    Delete a project security group.

    :param project_id: project UUID.
    :param group_id: security group UUID.
    :param networking: networking service.
    """
    await networking.delete_security_group(project_id, group_id)


@project_networking_router.post(
    "/security-groups/{group_id}/apply/{node_id}",
    dependencies=[Depends(platform_admin), Depends(require_csrf)],
)
async def apply_security_group_to_node(
    project_id: UUID,
    group_id: UUID,
    node_id: UUID,
    networking: Annotated[NetworkingService, Depends(get_networking_service)],
) -> SecurityGroupView:
    """
    Compile and apply a security group as a libvirt nwfilter on ``node_id``; platform admins only.

    :param project_id: project UUID.
    :param group_id: security group UUID.
    :param node_id: destination node UUID.
    :param networking: networking service.
    """
    return await networking.apply_security_group_to_node(project_id, group_id, node_id)
