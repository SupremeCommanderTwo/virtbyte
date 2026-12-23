"""
Queries over discovered VMs and infrastructure events, and event retention.
"""

from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.list_queries import (
    MAX_PAGE_SIZE,
    DiscoveredVmQuery,
    InventoryEventQuery,
    InventoryNetworkQuery,
    InventoryPoolQuery,
)
from virtbyte_backend.errors import DiscoveredVmNotFoundError
from virtbyte_backend.repositories.inventory import InventoryRepository
from virtbyte_backend.schemas.common import node_observation_stale
from virtbyte_backend.schemas.inventory import (
    EventItem,
    EventPage,
    NetworkItem,
    NetworkPage,
    PoolItem,
    PoolPage,
    VmItem,
    VmPage,
)

__all__ = ["InventoryService"]


class InventoryService:
    """
    Reads the VM inventory and the event log; the collector writes them.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param policy: decides which observations are stale.
        :param clock: the source of the current time.
        """
        self._inventory = InventoryRepository(session)
        self._policy = policy
        self._clock = clock

    async def list_vms(
        self,
        query: DiscoveredVmQuery,
    ) -> VmPage:
        """
        Return a page of VMs, across clusters unless filtered, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of VMs, across clusters unless filtered, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        records = await self._inventory.vms(query.lookahead())
        now = self._clock()
        return VmPage.from_items(
            [
                VmItem.of(r.vm, r.node, r.cluster_name, stale=node_observation_stale(r.node, now, self._policy))
                for r in records
            ],
            query.limit,
        )

    async def get_vm(self, vm_id: UUID) -> VmItem:
        """
        Return one VM.

        :param vm_id: the inventory id of the VM.
        :raises DiscoveredVmNotFoundError: if it does not exist, or is no longer on its node.
        :return: One VM.
        """
        record = await self._inventory.vm(vm_id)
        if record is None:
            raise DiscoveredVmNotFoundError(str(vm_id))

        return VmItem.of(
            record.vm,
            record.node,
            record.cluster_name,
            stale=node_observation_stale(record.node, self._clock(), self._policy),
        )

    async def list_events(self, query: InventoryEventQuery) -> EventPage:
        """
        Return a page of events, newest first.

        :param query: paging and filter criteria.
        :return: A page of events, newest first.
        """
        query = query.capped(MAX_PAGE_SIZE)
        records = await self._inventory.events(query.lookahead())
        return EventPage.from_items([EventItem.of(record.event, record.node_name) for record in records], query.limit)

    async def list_pools(self, query: InventoryPoolQuery) -> PoolPage:
        """
        Return a page of storage pools, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of storage pools, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        records = await self._inventory.pools(query.lookahead())
        now = self._clock()
        return PoolPage.from_items(
            [
                PoolItem.of(r.pool, r.node, r.cluster_name, stale=node_observation_stale(r.node, now, self._policy))
                for r in records
            ],
            query.limit,
        )

    async def list_networks(self, query: InventoryNetworkQuery) -> NetworkPage:
        """
        Return a page of networks, ordered by id.

        :param query: paging and filter criteria.
        :return: A page of networks, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        records = await self._inventory.networks(query.lookahead())
        now = self._clock()
        return NetworkPage.from_items(
            [
                NetworkItem.of(
                    r.network, r.node, r.cluster_name, stale=node_observation_stale(r.node, now, self._policy)
                )
                for r in records
            ],
            query.limit,
        )

    async def prune_events(self, retention: timedelta) -> int:
        """
        Delete events older than the retention.

        :param retention: how long events are kept.
        :return: how many were deleted.
        """
        return await self._inventory.prune_events(self._clock() - retention)
