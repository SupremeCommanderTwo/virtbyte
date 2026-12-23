"""
Decide, from facts alone, whether and where a new VM fits.

No database, HTTP or libvirt here: the service gathers the facts under locks and
this module judges them, so the rules can be read and tested on their own. They are
deliberately conservative: no CPU overcommit, a fixed memory reserve for the host,
and storage that counts every reserved disk against what the pool reports free.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from virtbyte_backend.domain.rules import Refusal, first_refusal

__all__ = [
    "GIB",
    "HOST_MEMORY_RESERVE",
    "Fit",
    "HostFacts",
    "NetworkFacts",
    "PoolFacts",
    "Wanted",
    "best",
    "judge",
    "resize_refusal",
]

GIB: Final[int] = 1 << 30
HOST_MEMORY_RESERVE = GIB
SUPPORTED_ARCHITECTURE: Final[str] = "x86_64"
SUPPORTED_POOL_TYPES: Final[frozenset[str]] = frozenset({"dir", "netfs", "iscsi", "logical"})


@dataclass(frozen=True, slots=True)
class HostFacts:
    """
    What is known about one node at placement time.
    """

    node_id: UUID
    online: bool
    maintenance: bool
    can_provision: bool
    can_receive_images: bool
    can_cloud_init: bool
    kvm: bool
    architecture: str
    logical_cpus: int
    memory_total_bytes: int
    reserved_vcpus: int
    reserved_memory_bytes: int
    names_in_use: frozenset[str]


@dataclass(frozen=True, slots=True)
class PoolFacts:
    """
    One storage pool of a node.
    """

    pool_id: UUID
    kind: str
    running: bool
    available_bytes: int
    reserved_bytes: int


@dataclass(frozen=True, slots=True)
class NetworkFacts:
    """
    One network of a node.
    """

    network_id: UUID
    active: bool


@dataclass(frozen=True, slots=True)
class Wanted:
    """
    The VM to place.
    """

    name: str
    vcpus: int
    memory_bytes: int
    disk_bytes: int
    from_image: bool
    cloud_init: bool
    require_kvm: bool


@dataclass(frozen=True, slots=True)
class Fit:
    """
    An acceptable pair and how much memory it would leave.
    """

    host: HostFacts
    pool: PoolFacts
    network: NetworkFacts
    remaining_memory: int


@dataclass(frozen=True, slots=True)
class Candidate:
    """
    One node, pool and network, and the VM they are asked to take.
    """

    host: HostFacts
    pool: PoolFacts
    network: NetworkFacts
    wanted: Wanted


@dataclass(frozen=True, slots=True)
class Resize:
    """
    A VM that is to grow on its node.
    """

    host: HostFacts
    vcpus: int
    memory_bytes: int


# Why a node, pool or network can never take the VM right now, in the order they are checked.
UNUSABLE = (
    Refusal[Candidate](lambda c: not c.host.online, "the node is not online with fresh data"),
    Refusal[Candidate](lambda c: c.host.maintenance, "the node is in maintenance"),
    Refusal[Candidate](lambda c: not c.host.can_provision, "the agent has not enabled provisioning"),
    Refusal[Candidate](
        lambda c: c.wanted.from_image and not c.host.can_receive_images, "the agent cannot receive images"
    ),
    Refusal[Candidate](
        lambda c: c.wanted.cloud_init and not c.host.can_cloud_init, "the agent cannot build cloud-init media"
    ),
    Refusal[Candidate](lambda c: c.wanted.require_kvm and not c.host.kvm, "the node does not offer KVM"),
    Refusal[Candidate](
        lambda c: c.host.architecture != SUPPORTED_ARCHITECTURE,
        lambda c: f"unsupported architecture {c.host.architecture}",
    ),
    Refusal[Candidate](
        lambda c: c.pool.kind not in SUPPORTED_POOL_TYPES or not c.pool.running,
        "the pool is not an active storage pool",
    ),
    Refusal[Candidate](lambda c: not c.network.active, "the network is not active"),
    Refusal[Candidate](lambda c: c.wanted.name in c.host.names_in_use, "the name is already used on the node"),
)

# Why a usable candidate has no room for the VM: no overcommit of CPUs, a memory reserve for the host,
# and every reserved disk counted against what the pool reports free.
OUT_OF_ROOM = (
    Refusal[Candidate](lambda c: _memory_left(c.host, c.wanted.memory_bytes) < 0, "not enough memory on the node"),
    Refusal[Candidate](lambda c: _cpus_exceeded(c.host, c.wanted.vcpus), "not enough CPUs on the node (no overcommit)"),
    Refusal[Candidate](
        lambda c: c.pool.available_bytes - c.pool.reserved_bytes < c.wanted.disk_bytes,
        "not enough free space in the pool",
    ),
)

RESIZE = (
    Refusal[Resize](lambda r: not r.host.online, "the node is not online with fresh data"),
    Refusal[Resize](lambda r: _memory_left(r.host, r.memory_bytes) < 0, "not enough memory on the node"),
    Refusal[Resize](lambda r: _cpus_exceeded(r.host, r.vcpus), "not enough CPUs on the node (no overcommit)"),
)


def judge(host: HostFacts, pool: PoolFacts, network: NetworkFacts, wanted: Wanted) -> Fit | str:
    """
    Judge one candidate.

    :param host: the node.
    :param pool: its pool.
    :param network: its network.
    :param wanted: the VM to place.
    :return: the fit, or the first reason it is not acceptable.
    """
    candidate = Candidate(host, pool, network, wanted)
    reason = first_refusal((*UNUSABLE, *OUT_OF_ROOM), candidate)
    if reason is not None:
        return reason

    return Fit(host, pool, network, _memory_left(host, wanted.memory_bytes))


def best(fits: list[Fit]) -> Fit:
    """
    Pick the fit that leaves the most memory, ties broken by ascending ids.

    :param fits: acceptable candidates; not empty.
    """
    return min(
        fits,
        key=lambda fit: (
            -fit.remaining_memory,
            str(fit.host.node_id),
            str(fit.pool.pool_id),
            str(fit.network.network_id),
        ),
    )


def resize_refusal(host: HostFacts, vcpus: int, memory_bytes: int) -> str | None:
    """
    Say why a VM cannot grow to this size on its node, or ``None`` if it can.

    The host facts must already leave the VM itself out.

    :param host: the node, without the VM being resized.
    :param vcpus: the target vCPU count.
    :param memory_bytes: the target memory.
    """
    return first_refusal(RESIZE, Resize(host, vcpus, memory_bytes))


def _memory_left(host: HostFacts, memory_bytes: int) -> int:
    """
    Return the memory a node has left after reserving ``memory_bytes`` more; negative if it does not fit.

    :param host: the node.
    :param memory_bytes: the memory to add to what is reserved.
    :return: The memory a node has left after reserving ``memory_bytes`` more; negative if it does not fit.
    """
    return host.memory_total_bytes - HOST_MEMORY_RESERVE - host.reserved_memory_bytes - memory_bytes


def _cpus_exceeded(host: HostFacts, vcpus: int) -> bool:
    """
    Say whether reserving ``vcpus`` more would use more CPUs than the node has.

    :param host: the node.
    :param vcpus: the vCPUs to add to what is reserved.
    """
    return host.reserved_vcpus + vcpus > host.logical_cpus
