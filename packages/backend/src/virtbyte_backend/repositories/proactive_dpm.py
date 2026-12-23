"""
SQLAlchemy repository for Proactive HA health events, host power states, and DPM recommendations.
"""

from uuid import UUID

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    ClusterResiliencePolicy,
    DiscoveredVm,
    DpmRecommendation,
    HostPowerState,
    ManagedVm,
    Node,
    ProactiveHealthEvent,
)

__all__ = ["ProactiveDpmRepository"]


class ProactiveDpmRepository:
    """
    Async persistence queries for Proactive HA and Distributed Power Management.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the request async database session.

        :param session: active SQLAlchemy async session.
        """
        self._session = session

    async def get_policy(self, cluster_id: UUID) -> ClusterResiliencePolicy | None:
        """
        Fetch the cluster resilience policy row if configured.

        :param cluster_id: cluster UUID.
        :return: The cluster resilience policy row if configured.
        """
        stmt = select(ClusterResiliencePolicy).where(ClusterResiliencePolicy.cluster_id == cluster_id)
        return (await self._session.scalars(stmt)).one_or_none()

    async def cluster_nodes(self, cluster_id: UUID) -> list[Node]:
        """
        List all non-revoked nodes in ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: All non-revoked nodes in ``cluster_id``.
        """
        stmt = select(Node).where(Node.cluster_id == cluster_id, Node.revoked.is_(False)).order_by(Node.name)
        return list((await self._session.scalars(stmt)).all())

    async def running_cluster_vms(self, node_ids: list[UUID]) -> list[ManagedVm]:
        """
        List adopted non-deleted running VMs across ``node_ids``.

        :param node_ids: cluster node UUIDs.
        :return: The list of adopted non-deleted running VMs across ``node_ids``.
        """
        if not node_ids:
            return []

        stmt = (
            select(ManagedVm)
            .join(
                DiscoveredVm,
                and_(DiscoveredVm.node_id == ManagedVm.node_id, DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid),
            )
            .where(
                ManagedVm.node_id.in_(node_ids),
                ManagedVm.adopted.is_(True),
                ManagedVm.deleted_at.is_(None),
                DiscoveredVm.state == "running",
            )
            .order_by(ManagedVm.name)
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_power_states(self, node_ids: list[UUID]) -> dict[UUID, HostPowerState]:
        """
        Fetch recorded power states keyed by ``node_id``.

        :param node_ids: cluster node UUIDs.
        :return: Recorded power states keyed by ``node_id``.
        """
        if not node_ids:
            return {}

        stmt = select(HostPowerState).where(HostPowerState.node_id.in_(node_ids))
        return {row.node_id: row for row in (await self._session.scalars(stmt)).all()}

    async def get_power_state(self, node_id: UUID) -> HostPowerState | None:
        """
        Fetch power state row for one node.

        :param node_id: node UUID.
        :return: Power state row for one node.
        """
        return await self._session.get(HostPowerState, node_id)

    async def save_power_state(self, row: HostPowerState) -> None:
        """
        Persist or update a ``HostPowerState`` row.

        :param row: host power state ORM row.
        """
        self._session.add(row)
        await self._session.flush()

    async def list_recommendations(self, cluster_id: UUID) -> list[DpmRecommendation]:
        """
        List recent DPM standby/wake recommendations for ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of recent DPM standby/wake recommendations for ``cluster_id``.
        """
        stmt = (
            select(DpmRecommendation)
            .where(DpmRecommendation.cluster_id == cluster_id)
            .order_by(DpmRecommendation.created_at.desc())
            .limit(100)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_recommendation(self, cluster_id: UUID, rec_id: UUID) -> DpmRecommendation | None:
        """
        Fetch one DPM recommendation scoped to ``cluster_id``.

        :param cluster_id: cluster UUID.
        :param rec_id: recommendation UUID.
        :return: One DPM recommendation scoped to ``cluster_id``.
        """
        stmt = select(DpmRecommendation).where(
            DpmRecommendation.cluster_id == cluster_id, DpmRecommendation.id == rec_id
        )
        return (await self._session.scalars(stmt)).one_or_none()

    async def clear_pending_recommendations(self, cluster_id: UUID) -> None:
        """
        Remove stale ``PENDING`` DPM recommendations before writing fresh ones.

        :param cluster_id: cluster UUID.
        """
        stmt = delete(DpmRecommendation).where(
            DpmRecommendation.cluster_id == cluster_id, DpmRecommendation.status == "PENDING"
        )
        await self._session.execute(stmt)

    async def add_recommendation(self, rec: DpmRecommendation) -> None:
        """
        Persist a newly computed ``DpmRecommendation``.

        :param rec: recommendation ORM row.
        """
        self._session.add(rec)
        await self._session.flush()

    async def list_health_events(self, cluster_id: UUID) -> list[ProactiveHealthEvent]:
        """
        List recent Proactive HA health events for ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of recent Proactive HA health events for ``cluster_id``.
        """
        stmt = (
            select(ProactiveHealthEvent)
            .where(ProactiveHealthEvent.cluster_id == cluster_id)
            .order_by(ProactiveHealthEvent.created_at.desc())
            .limit(100)
        )
        return list((await self._session.scalars(stmt)).all())

    async def add_health_event(self, event: ProactiveHealthEvent) -> None:
        """
        Persist a recorded Proactive HA health event.

        :param event: health event ORM row.
        """
        self._session.add(event)
        await self._session.flush()
