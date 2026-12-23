"""
Creating and reading clusters.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import ClusterExistsError, ClusterNotFoundError, DuplicateError
from virtbyte_backend.models import Cluster
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.schemas.clusters import ClusterPage, ClusterView
from virtbyte_backend.schemas.pagination import ForwardPageParams

__all__ = ["ClusterService"]


class ClusterService:
    """
    Cluster queries and commands.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param policy: decides which nodes count as reporting.
        :param clock: the source of the current time.
        """
        self._clusters = ClusterRepository(session)
        self._audit = AuditRepository(session)
        self._policy = policy
        self._clock = clock

    async def list_clusters(self, *, page: ForwardPageParams) -> ClusterPage:
        """
        Return a page of clusters ordered by id.

        :param page: cursor and requested page size.
        :return: A page of clusters ordered by id.
        """
        clusters = await self._clusters.page(after=page.after, limit=page.fetch_limit)
        return ClusterPage.from_items([await self._summarize(cluster) for cluster in clusters], page.limit)

    async def get_cluster(self, cluster_id: UUID) -> ClusterView:
        """
        Return one cluster.

        :param cluster_id: the cluster.
        :raises ClusterNotFoundError: if it does not exist.
        :return: One cluster.
        """
        cluster = await self._clusters.get(cluster_id)
        if cluster is None:
            raise ClusterNotFoundError(str(cluster_id))

        return await self._summarize(cluster)

    async def create_cluster(self, name: str, *, audit: AuditContext) -> ClusterView:
        """
        Create a cluster and audit it.

        :param name: the cluster's name, unique ignoring case.
        :param audit: actor and request correlation ID.

        :raises ClusterExistsError: if the name is taken.
        """
        cluster = Cluster(name=name)
        try:
            await self._clusters.add(cluster)
            self._audit.management(
                ManagementAuditTarget(cluster_id=cluster.id), "cluster.create", audit, {"name": name}
            )
        except DuplicateError as error:
            raise ClusterExistsError(name) from error

        return ClusterView(id=cluster.id, name=cluster.name, node_count=0, reporting_count=0)

    async def _summarize(self, cluster: Cluster) -> ClusterView:
        """
        Count a cluster's nodes and those that are reporting.

        :param cluster: the cluster.
        """
        nodes = await self._clusters.nodes_of(cluster.id)
        now = self._clock()
        reporting = sum(
            status_of(NodeFreshness(node.revoked, node.last_seen_at, False), now, self._policy) == NodeStatus.ONLINE
            for node in nodes
        )
        return ClusterView(id=cluster.id, name=cluster.name, node_count=len(nodes), reporting_count=reporting)
