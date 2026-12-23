"""
``GET /v1/observation``: what the host and the hypervisor look like now.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import NoDomainError

from virtbyte_agent.collectors.hypervisor import HypervisorIdentityCache, collect_domain
from virtbyte_agent.collectors.observe import observe
from virtbyte_agent.dependencies import get_capabilities, get_hypervisor_identity, get_observer
from virtbyte_contracts.agent import CAPABILITY_DOMAIN_OBSERVATION, DOMAIN_OBSERVATIONS_PATH, OBSERVATION_PATH
from virtbyte_contracts.observation import NodeObservation, ObservedVm

__all__ = ["router"]

router = APIRouter()


@router.get(OBSERVATION_PATH, response_model=NodeObservation)
async def read_observation(
    client: Annotated[AsyncLibvirtClient, Depends(get_observer)],
    capabilities: Annotated[list[str], Depends(get_capabilities)],
    cache: Annotated[HypervisorIdentityCache, Depends(get_hypervisor_identity)],
) -> NodeObservation:
    """
    Sample the host and the hypervisor.

    :param client: the libvirt connection.
    :param capabilities: what this agent offers beyond observing.
    :param cache: Connection-scoped static metadata cache.
    """
    return await observe(client, [*capabilities, CAPABILITY_DOMAIN_OBSERVATION], cache)


@router.get(DOMAIN_OBSERVATIONS_PATH + "/{domain_uuid}", response_model=ObservedVm)
async def read_domain_observation(
    domain_uuid: UUID, client: Annotated[AsyncLibvirtClient, Depends(get_observer)]
) -> ObservedVm:
    """
    Read a single domain's current state for incremental reconciliation.

    :param domain_uuid: Libvirt domain identity.
    :param client: Independent monitoring connection.
    :raises HTTPException: If the domain disappeared.
    :return: Current domain observation.
    """
    try:
        return await collect_domain(client, domain_uuid)
    except NoDomainError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "domain does not exist") from error
