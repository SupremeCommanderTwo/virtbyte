"""
Inventory repository queries and hypervisor-scan reconciliation writes.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.events import EventKind, InfrastructureNotice
from virtbyte_backend.domain.list_queries import (
    DiscoveredVmQuery,
    InventoryEventQuery,
    InventoryNetworkQuery,
    InventoryPoolQuery,
)
from virtbyte_backend.models import (
    Cluster,
    DiscoveredVm,
    InfrastructureEvent,
    ManagedStoragePool,
    Network,
    NetworkPort,
    Node,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.filters import contains_text
from virtbyte_backend.repositories.inventory.records import (
    EventRecord,
    NetworkRecord,
    PoolRecord,
    VmRecord,
    vms_query,
)
from virtbyte_contracts.observation import NetworkObservation, ObservedVm, StoragePoolObservation

__all__ = ["InventoryRepository"]


class InventoryRepository:
    """
    Writes of discovered VMs, pools, networks and infrastructure events.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's or worker's database session.
        """
        self._session = session

    async def vms(
        self,
        query: DiscoveredVmQuery,
    ) -> list[VmRecord]:
        """
        Return a page of discovered VMs, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of discovered VMs, ordered by id.
        """
        statement = vms_query().order_by(DiscoveredVm.id).limit(query.limit)

        if query.cluster_id is not None:
            statement = statement.where(Node.cluster_id == query.cluster_id)

        if query.node_id is not None:
            statement = statement.where(DiscoveredVm.node_id == query.node_id)

        if query.state is not None:
            statement = statement.where(DiscoveredVm.state == query.state.value)

        if query.name_contains:
            statement = statement.where(contains_text(query.name_contains, DiscoveredVm.name))

        if query.after is not None:
            statement = statement.where(DiscoveredVm.id > query.after)

        rows = (await self._session.execute(statement)).all()
        return [VmRecord(vm, node, name) for vm, node, name in rows]

    async def vm(self, vm_id: UUID) -> VmRecord | None:
        """
        Return one discovered VM, or ``None``.

        :param vm_id: the inventory id of the VM.
        :return: One discovered VM, or ``None``.
        """
        row = (await self._session.execute(vms_query().where(DiscoveredVm.id == vm_id))).first()
        return None if row is None else VmRecord(*row)

    async def events(self, query: InventoryEventQuery) -> list[EventRecord]:
        """
        Return a page of events, newest first.

        :param query: paging and filter criteria.
        :return: A page of events, newest first.
        """
        statement = select(InfrastructureEvent, Node.name).join(Node, Node.id == InfrastructureEvent.node_id)
        statement = statement.order_by(InfrastructureEvent.id.desc()).limit(query.limit)

        if query.cluster_id is not None:
            statement = statement.where(InfrastructureEvent.cluster_id == query.cluster_id)

        if query.node_id is not None:
            statement = statement.where(InfrastructureEvent.node_id == query.node_id)

        if query.kind is not None:
            statement = statement.where(InfrastructureEvent.kind == query.kind.value)

        if query.before is not None:
            statement = statement.where(InfrastructureEvent.id < query.before)

        rows = (await self._session.execute(statement)).all()
        return [EventRecord(event, name) for event, name in rows]

    async def pools(self, query: InventoryPoolQuery) -> list[PoolRecord]:
        """
        Return a page of storage pools, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of storage pools, ordered by id.
        """
        statement = (
            select(StoragePool, Node, Cluster.name)
            .join(Node, Node.id == StoragePool.node_id)
            .join(Cluster, Cluster.id == Node.cluster_id)
            .order_by(StoragePool.id)
            .limit(query.limit)
        )

        if query.cluster_id is not None:
            statement = statement.where(Node.cluster_id == query.cluster_id)

        if query.node_id is not None:
            statement = statement.where(StoragePool.node_id == query.node_id)

        if query.pool_type is not None:
            statement = statement.where(StoragePool.type == query.pool_type)

        if query.after is not None:
            statement = statement.where(StoragePool.id > query.after)

        rows = (await self._session.execute(statement)).all()
        return [PoolRecord(pool, node, name) for pool, node, name in rows]

    async def networks(self, query: InventoryNetworkQuery) -> list[NetworkRecord]:
        """
        Return a page of networks, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of networks, ordered by id.
        """
        statement = (
            select(Network, Node, Cluster.name)
            .join(Node, Node.id == Network.node_id)
            .join(Cluster, Cluster.id == Node.cluster_id)
            .order_by(Network.id)
            .limit(query.limit)
        )

        if query.cluster_id is not None:
            statement = statement.where(Node.cluster_id == query.cluster_id)

        if query.node_id is not None:
            statement = statement.where(Network.node_id == query.node_id)

        if query.after is not None:
            statement = statement.where(Network.id > query.after)

        rows = (await self._session.execute(statement)).all()
        return [NetworkRecord(network, node, name) for network, node, name in rows]

    async def prune_events(self, recorded_before: datetime) -> int:
        """
        Delete events recorded before a moment.

        :param recorded_before: the cutoff.
        :return: how many were deleted.
        """
        statement = delete(InfrastructureEvent).where(InfrastructureEvent.recorded_at < recorded_before)
        result = await self._session.execute(statement)
        if not isinstance(result, CursorResult):
            raise RuntimeError("event deletion did not return a cursor result")

        return int(result.rowcount)

    async def sync_vms(self, node: Node, vms: list[ObservedVm], now: datetime) -> None:
        """
        Make the node's stored VMs equal the scan, recording each difference.

        :param node: the node scanned.
        :param vms: every domain the node reported.
        :param now: the time the scan was received.
        """
        scanned = {vm.uuid: vm for vm in vms}
        statement = select(DiscoveredVm).where(DiscoveredVm.node_id == node.id)
        stored = {row.domain_uuid: row for row in await self._session.scalars(statement)}

        for domain, gone in stored.items():
            if domain not in scanned:
                await self._session.delete(gone)
                self.record_event(node, InfrastructureNotice(EventKind.VM_REMOVED, now, domain, gone.name))

        for domain, vm in scanned.items():
            known = stored.get(domain)
            if known is None:
                self._add(node, vm, now)
                continue

            self._update(node, known, vm, now)

    async def sync_domain(self, node: Node, vm: ObservedVm, now: datetime) -> None:
        """
        Reconcile one observed domain while retaining unrelated inventory entries.

        :param node: Locked node.
        :param vm: Current domain observation.
        :param now: Receipt time.
        """
        statement = select(DiscoveredVm).where(DiscoveredVm.node_id == node.id, DiscoveredVm.domain_uuid == vm.uuid)
        known = await self._session.scalar(statement)
        if known is None:
            self._add(node, vm, now)
        else:
            self._update(node, known, vm, now)

    async def sync_pools(self, node: Node, pools: list[StoragePoolObservation], now: datetime) -> None:
        """
        Make the node's stored storage pools equal a successful pool scan.

        :param node: the node scanned.
        :param pools: every pool it reported.
        :param now: the time the scan was received.
        """
        scanned = {pool.uuid: pool for pool in pools}
        statement = select(StoragePool).where(StoragePool.node_id == node.id)
        stored = {row.pool_uuid: row for row in await self._session.scalars(statement)}

        for identity, gone in stored.items():
            if identity in scanned:
                continue

            if await self._pool_in_use(gone):
                gone.state = "inactive"
                continue

            await self._session.delete(gone)

        managed_rows = list(
            await self._session.scalars(select(ManagedStoragePool).where(ManagedStoragePool.node_id == node.id))
        )
        shared_by_uuid = {m.libvirt_uuid: m.shared_key for m in managed_rows if m.libvirt_uuid and m.shared_key}
        shared_by_name = {m.name: m.shared_key for m in managed_rows if m.shared_key}

        for identity, pool in scanned.items():
            row = stored.get(identity)
            if row is None:
                row = StoragePool(node_id=node.id, pool_uuid=identity, first_seen_at=now)
                self._session.add(row)

            row.name, row.type, row.state = pool.name, pool.type, pool.state.value
            row.capacity_bytes = pool.capacity_bytes
            row.allocation_bytes = pool.allocation_bytes

            row.available_bytes = pool.available_bytes
            row.target_path = pool.target_path
            if identity in shared_by_uuid or pool.name in shared_by_name:
                row.shared_key = shared_by_uuid.get(identity) or shared_by_name.get(pool.name)

    async def sync_networks(self, node: Node, networks: list[NetworkObservation], now: datetime) -> None:
        """
        Make the node's stored networks equal a successful network scan.

        :param node: the node scanned.
        :param networks: every network it reported.
        :param now: the time the scan was received.
        """
        scanned = {network.uuid: network for network in networks}
        statement = select(Network).where(Network.node_id == node.id)
        stored = {row.network_uuid: row for row in await self._session.scalars(statement)}

        for identity, gone in stored.items():
            if identity in scanned:
                continue

            if await self._network_in_use(gone):
                gone.active = False
                continue

            await self._session.delete(gone)

        for identity, network in scanned.items():
            row = stored.get(identity)
            if row is None:
                row = Network(node_id=node.id, network_uuid=identity, first_seen_at=now)
                self._session.add(row)

            row.name, row.active = network.name, network.active
            row.bridge, row.forward_mode = network.bridge, network.forward_mode

    def record_event(self, node: Node, notice: InfrastructureNotice) -> None:
        """
        Add an infrastructure event about a node or one of its domains.

        :param node: node the event concerns.
        :param notice: observed event and optional domain and detail fields.
        """
        details = dict(notice.details)
        if notice.name is not None:
            details["name"] = notice.name

        self._session.add(
            InfrastructureEvent(
                cluster_id=node.cluster_id,
                node_id=node.id,
                kind=notice.kind.value,
                domain_uuid=notice.domain_uuid,
                details=details,
                recorded_at=notice.now,
            )
        )

    async def _pool_in_use(self, pool: StoragePool) -> bool:
        """
        Tell whether a disk is reserved on the pool.

        :param pool: the pool.
        """
        used = await self._session.scalar(select(VirtualDisk.id).where(VirtualDisk.pool_id == pool.id).limit(1))
        return used is not None

    async def _network_in_use(self, network: Network) -> bool:
        """
        Tell whether a port is attached to the network.

        :param network: the network.
        """
        used = await self._session.scalar(select(NetworkPort.id).where(NetworkPort.network_id == network.id).limit(1))
        return used is not None

    def _add(self, node: Node, vm: ObservedVm, now: datetime) -> None:
        """
        Store a newly discovered domain and record it.

        :param node: the node scanned.
        :param vm: the domain.
        :param now: the time the scan was received.
        """
        self._session.add(
            DiscoveredVm(
                node_id=node.id,
                domain_uuid=vm.uuid,
                name=vm.name,
                state=vm.state.value,
                vcpus=vm.vcpus,
                memory_bytes=vm.memory_bytes,
                first_seen_at=now,
                state_changed_at=now,
            )
        )
        self.record_event(
            node, InfrastructureNotice(EventKind.VM_DISCOVERED, now, vm.uuid, vm.name, details={"state": vm.state})
        )

    def _update(self, node: Node, row: DiscoveredVm, vm: ObservedVm, now: datetime) -> None:
        """
        Refresh a known domain, recording a change of power state.

        :param node: the node scanned.
        :param row: the stored domain.
        :param vm: the domain as scanned.
        :param now: the time the scan was received.
        """
        previous = row.state
        row.name, row.vcpus, row.memory_bytes = vm.name, vm.vcpus, vm.memory_bytes
        if previous == vm.state.value:
            return

        row.state = vm.state.value
        row.state_changed_at = now
        self.record_event(
            node,
            InfrastructureNotice(
                EventKind.VM_STATE_CHANGED, now, vm.uuid, vm.name, details={"previous": previous, "current": vm.state}
            ),
        )
