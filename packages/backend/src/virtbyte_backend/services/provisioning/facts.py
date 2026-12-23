"""
Host and storage-pool capacity fact gathering for VM placement and resize checks.
"""

from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.placement import HostFacts, PoolFacts
from virtbyte_backend.models import Node, StoragePool
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_contracts.agent import CAPABILITY_CLOUD_INIT, CAPABILITY_IMAGES, CAPABILITY_PROVISIONING

__all__ = ["PlacementFacts"]


class PlacementFacts:
    """
    Collects current host and storage-pool reservation facts from observed inventory.
    """

    def __init__(
        self,
        vms: ManagedVmRepository,
        storage: StorageRepository,
        policy: FreshnessPolicy,
        clock: Clock,
    ) -> None:
        """
        Initialise the fact collector.

        :param vms: VM repository.
        :param storage: storage pool repository.
        :param policy: node freshness thresholds.
        :param clock: current UTC clock.
        """
        self._vms = vms
        self._storage = storage
        self._policy = policy
        self._clock = clock

    async def host_facts(self, node: Node, exclude_vm: UUID | None = None) -> HostFacts:
        """
        Collect what placement needs to know about a node.

        :param node: the node, locked.
        :param exclude_vm: a managed VM to leave out, when it is the one being resized.
        """
        host = node.host or {}
        hypervisor = node.hypervisor or {}
        state = status_of(
            NodeFreshness(
                node.revoked, node.last_seen_at, bool(node.connection_error or node.host_error or node.hypervisor_error)
            ),
            self._clock(),
            self._policy,
        )
        vcpus, memory, names = await self._node_usage(node, exclude_vm)
        return HostFacts(
            node_id=node.id,
            online=state is NodeStatus.ONLINE and bool(host) and bool(hypervisor),
            maintenance=node.maintenance,
            can_provision=CAPABILITY_PROVISIONING in node.capabilities,
            can_receive_images=CAPABILITY_IMAGES in node.capabilities,
            can_cloud_init=CAPABILITY_CLOUD_INIT in node.capabilities,
            kvm=hypervisor.get("kvm_supported") is True,
            architecture=str(host.get("architecture", "")),
            logical_cpus=int(host.get("logical_cpus", 0)),
            memory_total_bytes=int(host.get("memory_total_bytes", 0)),
            reserved_vcpus=vcpus,
            reserved_memory_bytes=memory,
            names_in_use=names,
        )

    async def pool_facts(self, pool: StoragePool) -> PoolFacts:
        """
        Describe a pool and what is already reserved on it.

        :param pool: the pool.
        :return: A pool and what is already reserved on it.
        """
        return PoolFacts(
            pool_id=pool.id,
            kind=pool.type,
            running=pool.state == "running",
            available_bytes=pool.available_bytes,
            reserved_bytes=await self._storage.reserved_bytes(pool.id),
        )

    async def _node_usage(self, node: Node, exclude_vm: UUID | None) -> tuple[int, int, frozenset[str]]:
        """
        Sum the CPUs and memory a node's guests hold, managed or not, and its names.

        :param node: the node.
        :param exclude_vm: a managed VM to leave out of the sums.
        """
        managed = await self._vms.live_on_node(node.id)
        seen = {guest.domain_uuid: guest for guest in await self._vms.discovered_on_node(node.id)}

        vcpus = memory = 0
        names: set[str] = {vm.name for vm in managed}
        for vm in managed:
            observed = seen.pop(vm.libvirt_uuid, None)
            if vm.id == exclude_vm:
                continue

            vcpus += max(vm.vcpus, observed.vcpus if observed else 0)
            memory += max(vm.memory_bytes, observed.memory_bytes if observed else 0)

        for observed in seen.values():
            vcpus += observed.vcpus
            memory += observed.memory_bytes
            names.add(observed.name)

        return vcpus, memory, frozenset(names)
