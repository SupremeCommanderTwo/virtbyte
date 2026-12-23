"""
Repository queries and writes for cluster host compliance profiles and rolling remediation runs.
"""

from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import HostComplianceProfile, HostPatchRun, HostRemediationRun, Network, Node, StoragePool

__all__ = ["HostComplianceRepository"]

DEFAULT_LIST_REMEDIATION_RUNS_LIMIT: Final = 25


class HostComplianceRepository:
    """
    Persistence layer for cluster compliance baselines, node inventory inspection, and remediation runs.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind request-scoped async database session.

        :param session: active database session.
        """
        self._session = session

    async def get_profile(self, cluster_id: UUID) -> HostComplianceProfile | None:
        """
        Fetch the baseline compliance profile for ``cluster_id``, or ``None``.

        :param cluster_id: cluster UUID.
        :return: The baseline compliance profile for ``cluster_id``, or ``None``.
        """
        statement = select(HostComplianceProfile).where(HostComplianceProfile.cluster_id == cluster_id)
        return await self._session.scalar(statement)

    async def save_profile(self, profile: HostComplianceProfile) -> None:
        """
        Persist a new or modified ``HostComplianceProfile``.

        :param profile: profile ORM row.
        """
        self._session.add(profile)
        await self._session.flush()

    async def cluster_nodes(self, cluster_id: UUID) -> list[Node]:
        """
        List all non-revoked nodes in ``cluster_id`` ordered by name.

        :param cluster_id: cluster UUID.
        :return: All non-revoked nodes in ``cluster_id`` ordered by name.
        """
        statement = select(Node).where(Node.cluster_id == cluster_id, Node.revoked.is_(False)).order_by(Node.name)
        return list((await self._session.scalars(statement)).all())

    async def active_pool_names_by_node(self, node_ids: list[UUID]) -> dict[UUID, set[str]]:
        """
        Return running storage pool names keyed by ``node_id``.

        :param node_ids: cluster node UUIDs.
        :return: Running storage pool names keyed by ``node_id``.
        """
        if not node_ids:
            return {}

        statement = select(StoragePool.node_id, StoragePool.name).where(
            StoragePool.node_id.in_(node_ids), StoragePool.state == "running"
        )
        mapping: dict[UUID, set[str]] = {}
        for node_id, name in (await self._session.execute(statement)).all():
            mapping.setdefault(node_id, set()).add(name)

        return mapping

    async def active_network_names_by_node(self, node_ids: list[UUID]) -> dict[UUID, set[str]]:
        """
        Return active network names keyed by ``node_id``.

        :param node_ids: cluster node UUIDs.
        :return: Active network names keyed by ``node_id``.
        """
        if not node_ids:
            return {}

        statement = select(Network.node_id, Network.name).where(Network.node_id.in_(node_ids), Network.active.is_(True))
        mapping: dict[UUID, set[str]] = {}
        for node_id, name in (await self._session.execute(statement)).all():
            mapping.setdefault(node_id, set()).add(name)

        return mapping

    async def latest_patch_checks(self, node_ids: list[UUID]) -> dict[UUID, HostPatchRun]:
        """
        Return the newest ``check`` patch run for each node in ``node_ids``.

        :param node_ids: cluster node UUIDs.
        :return: The newest ``check`` patch run for each node in ``node_ids``.
        """
        if not node_ids:
            return {}

        statement = (
            select(HostPatchRun)
            .where(
                HostPatchRun.node_id.in_(node_ids), HostPatchRun.action == "check", HostPatchRun.state == "SUCCEEDED"
            )
            .order_by(HostPatchRun.node_id, HostPatchRun.created_at.desc(), HostPatchRun.id.desc())
        )
        latest: dict[UUID, HostPatchRun] = {}
        for run in (await self._session.scalars(statement)).all():
            if run.node_id not in latest:
                latest[run.node_id] = run

        return latest

    async def add_remediation_run(self, run: HostRemediationRun) -> None:
        """
        Persist a rolling cluster remediation run record.

        :param run: remediation run ORM row.
        """
        self._session.add(run)
        await self._session.flush()

    async def list_remediation_runs(
        self, cluster_id: UUID, *, limit: int = DEFAULT_LIST_REMEDIATION_RUNS_LIMIT
    ) -> list[HostRemediationRun]:
        """
        Return recent rolling remediation runs for ``cluster_id``, newest first.

        :param cluster_id: cluster UUID.
        :param limit: maximum records.
        :return: Recent rolling remediation runs for ``cluster_id``, newest first.
        """
        statement = (
            select(HostRemediationRun)
            .where(HostRemediationRun.cluster_id == cluster_id)
            .order_by(HostRemediationRun.created_at.desc(), HostRemediationRun.id.desc())
            .limit(limit)
        )
        return list((await self._session.scalars(statement)).all())
