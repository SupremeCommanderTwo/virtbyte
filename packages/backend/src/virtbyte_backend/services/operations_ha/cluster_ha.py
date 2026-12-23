"""
Control-plane replica heartbeats, leader lease election, and HA cluster status inspection.
"""

import socket
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.repositories.operations_ha import OperationsHaRepository
from virtbyte_backend.schemas.operations_ha import BackendReplicaView, HaClusterStatusView, HaLeaseView

__all__ = ["DEFAULT_LEASE_TTL", "ClusterHaService"]

DEFAULT_LEASE_TTL = timedelta(seconds=30)


class ClusterHaService:
    """
    Control-plane replica heartbeats, leader lease election and HA status inspection.
    """

    def __init__(self, session: AsyncSession, clock: Clock, backend_id: UUID, *, console_secret: str | None) -> None:
        """
        Initialise the control-plane HA service.

        :param session: request database session.
        :param clock: current UTC clock.
        :param backend_id: UUID identifying this backend replica process.
        :param console_secret: optional shared HMAC key enabling cross-replica console grants.
        """
        self._ops = OperationsHaRepository(session)
        self._clock = clock
        self._backend_id = backend_id
        self._console_secret = console_secret

    async def status(self, *, register_self: bool = True) -> HaClusterStatusView:
        """
        Optionally register this replica heartbeat and return cluster HA leases and replicas.

        :param register_self: whether to record/refresh this process in ``backend_replicas``.
        """
        now = self._clock()
        if register_self:
            await self._ops.upsert_replica(self._backend_id, socket.gethostname(), now)

        leases, replicas = await self._ops.list_ha_state()
        return HaClusterStatusView(
            this_backend_id=self._backend_id,
            multi_replica_ready=self._console_secret is not None or len(replicas) > 1,
            cross_replica_console_grants_enabled=self._console_secret is not None,
            leases=[HaLeaseView.of(lease, now=now) for lease in leases],
            replicas=[BackendReplicaView.of(r) for r in replicas],
        )

    async def try_acquire_leader(self, role: str, *, ttl: timedelta = DEFAULT_LEASE_TTL) -> bool:
        """
        Attempt to acquire or renew the HA leader lease for ``role`` on behalf of this replica.

        :param role: worker role (``collector`` or ``task_engine``).
        :param ttl: lease duration from now.
        """
        now = self._clock()
        await self._ops.upsert_replica(self._backend_id, socket.gethostname(), now)
        lease = await self._ops.acquire_or_renew_lease(role, self._backend_id, now, now + ttl)
        return lease.leader_id == self._backend_id

    async def step_down(self, role: str) -> HaClusterStatusView:
        """
        Relinquish leadership of ``role`` if held by this replica and return updated cluster state.

        :param role: leader role name.
        """
        await self._ops.step_down_lease(role, self._backend_id, self._clock())
        return await self.status(register_self=False)
