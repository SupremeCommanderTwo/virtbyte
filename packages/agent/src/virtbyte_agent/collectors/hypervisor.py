"""
What libvirt reports about the hypervisor and its domains.
"""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.client.types import DomainInfo
from libvirtpy.errors import LibvirtPyError
from libvirtpy.xml.domain import Domain

from virtbyte_contracts.observation import (
    HypervisorObservation,
    NetworkObservation,
    ObservedVm,
    StoragePoolObservation,
    StoragePoolState,
    VmRuntimeState,
)

__all__ = ["RUNTIME_STATES", "HypervisorIdentityCache", "collect_domain", "collect_hypervisor", "kvm_supported"]

KIB: Final[int] = 1024
IDENTITY_CACHE_SECONDS: Final = 60.0

RUNTIME_STATES: dict[DomainState, VmRuntimeState] = {
    DomainState.RUNNING: VmRuntimeState.RUNNING,
    DomainState.BLOCKED: VmRuntimeState.RUNNING,
    DomainState.PAUSED: VmRuntimeState.PAUSED,
    DomainState.PMSUSPENDED: VmRuntimeState.PAUSED,
    DomainState.SHUTDOWN: VmRuntimeState.SHUTTING_DOWN,
    DomainState.SHUTOFF: VmRuntimeState.STOPPED,
    DomainState.CRASHED: VmRuntimeState.CRASHED,
}

POOL_STATES: dict[int, StoragePoolState] = {
    0: StoragePoolState.INACTIVE,
    1: StoragePoolState.BUILDING,
    2: StoragePoolState.RUNNING,
    3: StoragePoolState.DEGRADED,
    4: StoragePoolState.INACCESSIBLE,
}


@dataclass(frozen=True, slots=True)
class HypervisorIdentity:
    """
    Infrequently changing hypervisor capabilities and version information.
    """

    kvm: bool
    driver: str
    library: int
    version: int


class HypervisorIdentityCache:
    """
    Reuse static libvirt metadata for a bounded interval without caching runtime state.
    """

    def __init__(self) -> None:
        """
        Initialize a cache scoped to one observation connection.
        """
        self._identity: HypervisorIdentity | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def get(self, client: AsyncLibvirtClient) -> HypervisorIdentity:
        """
        Read cached metadata or refresh it once when expired.

        :param client: Local monitoring connection.
        :return: Hypervisor static metadata.
        """
        async with self._lock:
            if self._identity is None or time.monotonic() >= self._expires:
                self._identity = await _identity(client)
                self._expires = time.monotonic() + IDENTITY_CACHE_SECONDS

            return self._identity


async def collect_hypervisor(
    client: AsyncLibvirtClient, cache: HypervisorIdentityCache | None = None
) -> HypervisorObservation:
    """
    Read the driver, versions, KVM support and domains from libvirt.

    :param client: the connection to the host's libvirt daemon.
    :param cache: Optional connection-scoped static metadata cache.
    :raises LibvirtPyError: if libvirt fails or is unreachable.
    :return: The driver, versions, KVM support and domains from libvirt.
    """
    identity = cache.get(client) if cache is not None else _identity(client)
    (pools, storage_error), (networks, network_error), vms, metadata = await asyncio.gather(
        _storage_pools(client), _networks(client), _domains(client), identity
    )
    return HypervisorObservation(
        kvm_supported=metadata.kvm,
        driver=metadata.driver,
        libvirt_version=metadata.library,
        hypervisor_version=metadata.version,
        vms=vms,
        storage_pools=pools,
        storage_error=storage_error,
        networks=networks,
        network_error=network_error,
    )


async def collect_domain(client: AsyncLibvirtClient, domain_uuid: UUID) -> ObservedVm:
    """
    Read one domain after an event without collecting unrelated host resources.

    :param client: Independent monitoring connection.
    :param domain_uuid: Libvirt domain identity.
    :return: Current typed VM observation.
    """
    domain = await client.lookup_domain(domain_uuid)
    info = await client.get_domain_info(domain_uuid)
    return _observed_domain(domain, info, {})


async def kvm_supported(client: AsyncLibvirtClient) -> bool:
    """
    Tell whether libvirt offers KVM acceleration for some guest.

    :param client: the connection to the host's libvirt daemon.
    """
    capabilities = await client.get_capabilities()
    return any(domain.type == "kvm" for guest in capabilities.guests for domain in guest.arch.domains)


async def _identity(client: AsyncLibvirtClient) -> HypervisorIdentity:
    """
    Read the static hypervisor metadata concurrently.

    :param client: Local monitoring connection.
    :return: Static metadata sample.
    """
    kvm, driver, library, version = await asyncio.gather(
        kvm_supported(client), client.get_driver_type(), client.get_library_version(), client.get_version()
    )
    return HypervisorIdentity(kvm, driver, library, version)


async def _storage_pools(client: AsyncLibvirtClient) -> tuple[list[StoragePoolObservation], str | None]:
    """
    Describe the storage pools; a failure is reported without hiding the VMs.

    :param client: the connection to the host's libvirt daemon.
    :return: The storage pools; a failure is reported without hiding the VMs.
    """
    try:
        observed = []
        for pool in await client.list_pools():
            info = await client.get_pool_info(pool)
            observed.append(
                StoragePoolObservation(
                    uuid=pool.uuid,
                    name=pool.name,
                    type=str(getattr(pool.type, "value", pool.type)),
                    state=POOL_STATES.get(int(info.state), StoragePoolState.UNKNOWN),
                    capacity_bytes=info.capacity,
                    allocation_bytes=info.allocation,
                    available_bytes=info.available,
                    target_path=pool.target.path if pool.target else None,
                )
            )
    except (LibvirtPyError, ValueError) as error:
        return [], f"storage collection failed: {type(error).__name__}: {error}"[:256]

    return observed, None


async def _networks(client: AsyncLibvirtClient) -> tuple[list[NetworkObservation], str | None]:
    """
    Describe the virtual networks; a failure is reported, not fatal.

    :param client: the connection to the host's libvirt daemon.
    :return: The virtual networks; a failure is reported, not fatal.
    """
    try:
        observed = []
        for network in await client.list_networks():
            forward = network.forward.mode if network.forward else None
            observed.append(
                NetworkObservation(
                    uuid=network.uuid,
                    name=network.name,
                    active=await client.is_network_active(network),
                    bridge=network.bridge.name if network.bridge else None,
                    forward_mode=str(getattr(forward, "value", forward)) if forward else None,
                )
            )
    except (LibvirtPyError, ValueError) as error:
        return [], f"network collection failed: {type(error).__name__}: {error}"[:256]

    return observed, None


async def _domains(client: AsyncLibvirtClient) -> list[ObservedVm]:
    """
    Describe every defined or running domain along with optional runtime telemetry.

    :param client: the connection to the host's libvirt daemon.
    :return: Every defined or running domain along with optional runtime telemetry.
    """
    stats_by_name = await _domain_stats(client)
    observed: list[ObservedVm] = []
    for domain in await client.list_domains():
        stats = stats_by_name.get(domain.name, {})
        info = _bulk_info(stats)
        if info is None:
            info = await client.get_domain_info(domain.name)

        observed.append(_observed_domain(domain, info, stats))

    return observed


def _bulk_info(stats: Mapping[str, int | float | bool | str]) -> DomainInfo | None:
    """
    Reuse complete bulk runtime statistics, falling back when essential fields are absent.

    :param stats: One domain's bulk statistics.
    :return: Equivalent runtime info when the required fields are present.
    """
    state = _nonneg_int(stats.get("state.state"))
    memory = _nonneg_int(stats.get("balloon.current"))
    vcpus = _nonneg_int(stats.get("vcpu.current"))
    if state is None or not memory or not vcpus:
        return None

    try:
        runtime = DomainState(state)
    except ValueError:
        return None

    if runtime not in (DomainState.RUNNING, DomainState.BLOCKED, DomainState.PAUSED):
        return None

    maximum = _nonneg_int(stats.get("balloon.maximum")) or memory
    cpu_time = _nonneg_int(stats.get("cpu.time")) or 0
    return DomainInfo(runtime, maximum, memory, vcpus, cpu_time)


def _observed_domain(domain: Domain, info: DomainInfo, raw_stats: Mapping[str, int | float | bool | str]) -> ObservedVm:
    """
    Assemble an observed VM from its basic info and bulk telemetry.

    :param domain: discovered domain.
    :param info: basic domain runtime info.
    :param raw_stats: normalized bulk statistics.
    """
    state = RUNTIME_STATES.get(info.state, VmRuntimeState.UNKNOWN)
    cpu_time_ns, memory_used_bytes, disk_rd, disk_wr, net_rx, net_tx = _extract_telemetry(info, state, raw_stats)
    return ObservedVm(
        uuid=domain.uuid,
        name=domain.name,
        state=state,
        vcpus=info.vcpus,
        memory_bytes=info.memory_kib * KIB,
        cpu_time_ns=cpu_time_ns,
        memory_used_bytes=memory_used_bytes,
        disk_read_bytes=disk_rd,
        disk_write_bytes=disk_wr,
        net_rx_bytes=net_rx,
        net_tx_bytes=net_tx,
    )


async def _domain_stats(client: AsyncLibvirtClient) -> dict[str, dict[str, int | float | bool | str]]:
    """
    Query bulk domain stats when supported by the daemon, returning empty dict on unsupported daemons.

    :param client: libvirt connection.
    """
    try:
        return await client.get_all_domain_stats()
    except LibvirtPyError, NotImplementedError, ValueError, TypeError:
        return {}


def _extract_telemetry(
    info: DomainInfo,
    state: VmRuntimeState,
    raw: Mapping[str, int | float | bool | str],
) -> tuple[int | None, int | None, int | None, int | None, int | None, int | None]:
    """
    Extract normalized CPU, memory, block I/O, and network byte counters for one domain.

    :param info: basic domain runtime info.
    :param state: normalized domain state.
    :param raw: bulk libvirt domain statistics dict for this domain.
    """
    cpu_time = _nonneg_int(raw.get("cpu.time"))
    if cpu_time is None and info.cpu_time_ns > 0:
        cpu_time = info.cpu_time_ns

    memory_used = _memory_used_bytes(info, state, raw)
    disk_rd = _sum_indexed(raw, count_key="block.count", item_template="block.{index}.rd.bytes")
    disk_wr = _sum_indexed(raw, count_key="block.count", item_template="block.{index}.wr.bytes")

    net_rx = _sum_indexed(raw, count_key="net.count", item_template="net.{index}.rx.bytes")
    net_tx = _sum_indexed(raw, count_key="net.count", item_template="net.{index}.tx.bytes")
    return cpu_time, memory_used, disk_rd, disk_wr, net_rx, net_tx


def _memory_used_bytes(
    info: DomainInfo, state: VmRuntimeState, raw: Mapping[str, int | float | bool | str]
) -> int | None:
    """
    Derive guest used memory in bytes from balloon stats, falling back to allocation when running.

    :param info: domain runtime info.
    :param state: normalized runtime state.
    :param raw: bulk domain statistics dictionary.
    """
    rss_kib = _nonneg_int(raw.get("balloon.rss"))
    if rss_kib is not None:
        return rss_kib * KIB

    avail_kib = _nonneg_int(raw.get("balloon.available"))
    unused_kib = _nonneg_int(raw.get("balloon.unused"))
    if avail_kib is not None and unused_kib is not None:
        return max(0, avail_kib - unused_kib) * KIB

    current_kib = _nonneg_int(raw.get("balloon.current"))
    if current_kib is not None and state is VmRuntimeState.RUNNING:
        return current_kib * KIB

    if state is VmRuntimeState.RUNNING and info.memory_kib > 0:
        return info.memory_kib * KIB

    return None


def _sum_indexed(raw: Mapping[str, int | float | bool | str], *, count_key: str, item_template: str) -> int | None:
    """
    Sum indexed counters like ``block.<i >.rd.bytes`` across all attached devices.

    :param raw: bulk domain statistics dictionary.
    :param count_key: counter key giving the number of devices.
    :param item_template: format string with ``{index}`` placeholder.
    """
    count = _nonneg_int(raw.get(count_key))
    if count is None:
        return None

    total = 0
    for index in range(min(count, 256)):
        value = _nonneg_int(raw.get(item_template.format(index=index)))
        if value is not None:
            total += value

    return total


def _nonneg_int(value: object) -> int | None:
    """
    Coerce a libvirt stat scalar to a non-negative integer, or ``None``.

    :param value: scalar value from domain stats.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None

    return value if value >= 0 else None
