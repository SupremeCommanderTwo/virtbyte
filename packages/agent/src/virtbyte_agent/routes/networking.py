"""
Host networking & security group endpoints (``CAPABILITY_NETWORK_ADMIN``).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from virtbyte_agent.dependencies import require_network_admin
from virtbyte_agent.services.networking import HostNetworkService
from virtbyte_contracts.agent import BONDS_PATH, FLOATING_IPS_PATH, NETWORKS_PATH, SECURITY_GROUPS_PATH
from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    HostBondResult,
    HostNetworkResult,
    SecurityGroupSpec,
    VirtualNetworkCreateSpec,
)

__all__ = ["router"]

router = APIRouter()


@router.post(NETWORKS_PATH, response_model=HostNetworkResult)
async def define_host_network(
    spec: VirtualNetworkCreateSpec,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> HostNetworkResult:
    """
    Create or update a persistent libvirt virtual network and ensure it is active.

    :param spec: typed network specification.
    :param networking: host network manager.
    """
    return await networking.apply_network(spec)


@router.delete(f"{NETWORKS_PATH}/{{network_uuid}}", status_code=204)
async def delete_host_network(
    network_uuid: UUID,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> None:
    """
    Destroy and undefine a libvirt network on this host.

    :param network_uuid: network UUID.
    :param networking: host network manager.
    """
    await networking.remove_network(network_uuid)


@router.post(SECURITY_GROUPS_PATH, response_model=dict[str, str])
async def define_security_group(
    spec: SecurityGroupSpec,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> dict[str, str]:
    """
    Define or update a libvirt nwfilter matching ``spec``.

    :param spec: typed security group rules.
    :param networking: host network manager.
    """
    name = await networking.apply_security_group(spec)
    return {"name": name}


@router.delete(f"{SECURITY_GROUPS_PATH}/{{name}}", status_code=204)
async def delete_security_group(
    name: str,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> None:
    """
    Remove a libvirt nwfilter by name.

    :param name: filter name.
    :param networking: host network manager.
    """
    await networking.remove_security_group(name)


@router.post(BONDS_PATH, response_model=HostBondResult)
async def define_host_bond(
    spec: HostBondCreateSpec,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> HostBondResult:
    """
    Define and start a host link bond interface on libvirt.

    :param spec: validated bond mode, slave NICs and addressing.
    :param networking: host network manager.
    """
    return await networking.apply_bond(spec)


@router.delete(f"{BONDS_PATH}/{{name}}", status_code=204)
async def delete_host_bond(
    name: str,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> None:
    """
    Destroy and undefine a host link bond interface by name.

    :param name: bond interface name.
    :param networking: host network manager.
    """
    await networking.remove_bond(name)


@router.post(FLOATING_IPS_PATH, response_model=dict[str, str])
async def sync_floating_ip(
    spec: FloatingIpSyncSpec,
    networking: Annotated[HostNetworkService, Depends(require_network_admin)],
) -> dict[str, str]:
    """
    Synchronize a floating IP nwfilter binding on this host agent.

    :param spec: floating IP binding or unbinding request.
    :param networking: host network manager.
    """
    name = await networking.sync_floating_ip(spec)
    return {"filter_name": name}
