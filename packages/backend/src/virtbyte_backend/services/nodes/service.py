"""
Node queries, collector observation ingestion, registration, and maintenance transitions.
"""

from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.events import EventKind, InfrastructureNotice
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import ClusterNotFoundError, InvalidRequestError, NodeNotFoundError
from virtbyte_backend.models import Node
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.inventory import InventoryRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.nodes import (
    MaintenanceRequest,
    NodeDetail,
    NodePage,
    NodeRegisterRequest,
    NodeSummary,
    ReplaceCertificateRequest,
)
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.services.nodes.validation import (
    MAINTENANCE_ACTIONS,
    apply_observation,
    require_changeable,
    validated_endpoint,
    validated_pin,
    validated_reason,
)
from virtbyte_contracts.observation import HypervisorObservation, NodeObservation, ObservedVm

__all__ = ["NodeService"]

MAX_ERROR_LENGTH: Final[int] = 256


class NodeService:
    """
    Node queries, the collector's writes, and maintenance commands.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param policy: the freshness thresholds.
        :param clock: the source of the current time.
        """
        self._nodes = NodeRepository(session)
        self._clusters = ClusterRepository(session)
        self._inventory = InventoryRepository(session)
        self._audit = AuditRepository(session)

        self.policy = policy
        self._clock = clock

    async def list_nodes(self, *, cluster_id: UUID | None, page: ForwardPageParams) -> NodePage:
        """
        Return a page of nodes ordered by id.

        :param cluster_id: only this cluster's nodes, or every node if ``None``.
        :param page: cursor and requested page size.
        :return: A page of nodes ordered by id.
        """
        rows = await self._nodes.page(cluster_id=cluster_id, after=page.after, limit=page.fetch_limit)
        now = self._clock()
        return NodePage.from_items(
            [NodeSummary.of(node, name, now=now, policy=self.policy) for node, name in rows], page.limit
        )

    async def get_node(self, node_id: UUID) -> NodeDetail:
        """
        Return one node.

        :param node_id: the node.
        :raises NodeNotFoundError: if it does not exist.
        :return: One node.
        """
        row = await self._nodes.named(node_id)
        if row is None:
            raise NodeNotFoundError(str(node_id))

        node, cluster_name = row
        return NodeDetail.of(node, cluster_name, now=self._clock(), policy=self.policy)

    async def active_nodes(self) -> list[Node]:
        """
        Return every node that is not revoked, for the collector to poll.

        :return: Every node that is not revoked, for the collector to poll.
        """
        return await self._nodes.active()

    async def active_node(self, node_id: UUID) -> Node | None:
        """
        Return a single non-revoked node by id, or ``None``.

        :param node_id: the node UUID.
        :return: A single non-revoked node by id, or ``None``.
        """
        node = await self._nodes.get(node_id)
        if node is None or node.revoked:
            return None

        return node

    async def record_observation(self, node_id: UUID, observation: NodeObservation) -> None:
        """
        Store a successful poll and reconcile the node's VMs with it.

        :param node_id: the node polled.
        :param observation: what the agent reported.
        """
        now = self._clock()
        node = await self._locked(node_id)
        self._note_restored(node, now)
        apply_observation(node, observation, now)
        await self._sync_inventory(node, observation, now)

    async def record_domain_observation(self, node_id: UUID, observed: ObservedVm) -> bool:
        """
        Reconcile one domain without treating the result as a fresh full-node sample.

        :param node_id: Node that supplied the targeted observation.
        :param observed: Current domain state.
        :return: Whether an existing full snapshot could be updated.
        """
        node = await self._locked(node_id)
        if node.revoked or node.hypervisor is None:
            return False

        snapshot = HypervisorObservation.model_validate(node.hypervisor)
        domains = {vm.uuid: vm for vm in snapshot.vms}
        previous = domains.get(observed.uuid)

        if previous is None:
            domains[observed.uuid] = observed
        else:
            domains[observed.uuid] = previous.model_copy(
                update={
                    "name": observed.name,
                    "state": observed.state,
                    "vcpus": observed.vcpus,
                    "memory_bytes": observed.memory_bytes,
                }
            )

        node.hypervisor = snapshot.model_copy(update={"vms": list(domains.values())}).model_dump(mode="json")
        await self._inventory.sync_domain(node, observed, self._clock())
        return True

    async def record_failure(self, node_id: UUID, reason: str) -> None:
        """
        Store a failed poll without touching the last good observation.

        :param node_id: the node polled.
        :param reason: a short description of the failure.
        """
        now = self._clock()
        short = reason[:MAX_ERROR_LENGTH]
        node = await self._locked(node_id)
        self._note_lost(node, now, short)

        node.last_attempt_at = now
        node.connection_error = short

    async def set_maintenance(self, node_id: UUID, body: MaintenanceRequest, *, audit: AuditContext) -> Node:
        """
        Record maintenance intent; it drains nothing and moves no guests.

        :param node_id: the node.
        :param body: requested node operation parameters.
        :param audit: actor and request correlation ID.

        """
        reason = validated_reason(body.enabled, body.reason)
        node = await self._locked(node_id)
        require_changeable(node, body.expected_version)

        node.maintenance = body.enabled
        node.maintenance_reason = reason
        node.configuration_version += 1
        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            MAINTENANCE_ACTIONS[body.enabled],
            audit,
            {"reason": reason, "version": node.configuration_version},
        )
        return node

    async def register(self, body: NodeRegisterRequest, *, audit: AuditContext) -> Node:
        """
        Manually register a host with an operator-provisioned mTLS certificate.

        :param body: requested node operation parameters.
        :param audit: actor and request correlation ID.

        """
        label = body.name.strip()
        if not 1 <= len(label) <= 128:
            raise InvalidRequestError("node name must be 1 to 128 characters")

        if await self._clusters.get(body.cluster_id) is None:
            raise ClusterNotFoundError(str(body.cluster_id))

        endpoint = validated_endpoint(body.agent_endpoint)
        pin = validated_pin(certificate_pem=body.certificate_pem, certificate_sha256=body.certificate_sha256)
        node = Node(cluster_id=body.cluster_id, name=label, endpoint=endpoint, certificate_sha256=pin)
        await self._nodes.add(node)

        self._audit.management(
            ManagementAuditTarget(cluster_id=body.cluster_id, node_id=node.id),
            "node.register",
            audit,
            {"name": label, "endpoint": endpoint, "pin_sha256": pin.hex()},
        )
        return node

    async def replace_certificate(self, node_id: UUID, body: ReplaceCertificateRequest, *, audit: AuditContext) -> Node:
        """
        Rotate the pinned leaf certificate fingerprint of an active node.

        :param node_id: the node.
        :param body: requested node operation parameters.
        :param audit: actor and request correlation ID.

        """
        pin = validated_pin(certificate_pem=body.certificate_pem, certificate_sha256=body.certificate_sha256)
        node = await self._locked(node_id)
        require_changeable(node, body.expected_version)

        node.certificate_sha256 = pin
        node.configuration_version += 1
        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            "node.certificate.replace",
            audit,
            {"pin_sha256": pin.hex(), "version": node.configuration_version},
        )
        return node

    async def revoke(self, node_id: UUID, *, audit: AuditContext) -> None:
        """
        Revoke a node so the collector stops calling it.

        :param node_id: the node.
        :param audit: actor and request correlation ID.

        :raises NodeNotFoundError: if the node does not exist.
        """
        node = await self._locked(node_id)
        node.revoked = True
        self._audit.management(ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id), "node.revoke", audit)

    async def _locked(self, node_id: UUID) -> Node:
        """
        Load a node and hold a row lock until the transaction ends.

        :param node_id: the node.
        :raises NodeNotFoundError: if it does not exist.
        :return: A node and hold a row lock until the transaction ends.
        """
        node = await self._nodes.lock(node_id)
        if node is None:
            raise NodeNotFoundError(str(node_id))

        return node

    def _note_restored(self, node: Node, now: datetime) -> None:
        """
        Record that a node that had been failing answers again.

        :param node: the locked node, before this poll is applied.
        :param now: the current time.
        """
        if node.connection_error is None or node.last_seen_at is None:
            return

        self._inventory.record_event(node, InfrastructureNotice(EventKind.NODE_CONNECTION_RESTORED, now))

    def _note_lost(self, node: Node, now: datetime, reason: str) -> None:
        """
        Record that a node that had been answering stopped.

        :param node: the locked node, before this failure is applied.
        :param now: the current time.
        :param reason: why the poll failed.
        """
        if node.connection_error is not None or node.last_seen_at is None:
            return

        self._inventory.record_event(
            node, InfrastructureNotice(EventKind.NODE_CONNECTION_LOST, now, details={"reason": reason})
        )

    async def _sync_inventory(self, node: Node, observation: NodeObservation, now: datetime) -> None:
        """
        Reconcile the VMs, pools and networks with a completed hypervisor scan.

        :param node: the locked node.
        :param observation: what the agent reported.
        :param now: the current time.
        """
        scan = observation.hypervisor
        if scan is None:
            return

        await self._inventory.sync_vms(node, scan.vms, now)
        if scan.storage_error is None:
            await self._inventory.sync_pools(node, scan.storage_pools, now)

        if scan.network_error is None:
            await self._inventory.sync_networks(node, scan.networks, now)
