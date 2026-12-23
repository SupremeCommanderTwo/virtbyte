"""
Combine the collectors into one observation, isolating each one's failures.
"""

import asyncio
import time
from typing import Final

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from pydantic import ValidationError

from virtbyte_agent.collectors.host import collect_host
from virtbyte_agent.collectors.hypervisor import HypervisorIdentityCache, collect_hypervisor
from virtbyte_contracts.observation import MAX_ERROR, HostObservation, HypervisorObservation, NodeObservation

__all__ = ["observe"]

MS_PER_SECOND: Final[int] = 1000


async def observe(
    client: AsyncLibvirtClient, capabilities: list[str] | None = None, cache: HypervisorIdentityCache | None = None
) -> NodeObservation:
    """
    Take one sample; a collector that fails reports its error instead of data.

    :param client: the connection to the host's libvirt daemon.
    :param capabilities: what the agent is allowed to do, advertised to the backend.
    :param cache: Optional static hypervisor metadata cache.
    """
    (host, host_error), (hypervisor, hypervisor_error) = await asyncio.gather(_host(), _hypervisor(client, cache))

    return NodeObservation(
        collected_at_unix_ms=int(time.time() * MS_PER_SECOND),
        capabilities=capabilities or [],
        host=host,
        host_error=host_error,
        hypervisor=hypervisor,
        hypervisor_error=hypervisor_error,
    )


async def _host() -> tuple[HostObservation | None, str | None]:
    """
    Run the host collector in a worker thread and capture its failure.
    """
    try:
        return await asyncio.to_thread(collect_host), None
    except (OSError, ValidationError) as error:
        return None, _describe("host", error)


async def _hypervisor(
    client: AsyncLibvirtClient, cache: HypervisorIdentityCache | None
) -> tuple[HypervisorObservation | None, str | None]:
    """
    Run the hypervisor collector and capture its failure.

    :param client: the connection to the host's libvirt daemon.
    :param cache: Static hypervisor metadata cache.
    """
    try:
        return await collect_hypervisor(client, cache), None
    except (LibvirtPyError, ValidationError, TimeoutError) as error:
        return None, _describe("libvirt", error)


def _describe(collector: str, error: Exception) -> str:
    """
    Return a short error that fits the contract.

    :param collector: which collector failed.
    :param error: what it raised.
    :return: A short error that fits the contract.
    """
    message = f"{collector} collection failed: {type(error).__name__}"
    detail = str(error).splitlines()[0] if str(error) else ""
    return f"{message}: {detail}"[:MAX_ERROR] if detail else message
