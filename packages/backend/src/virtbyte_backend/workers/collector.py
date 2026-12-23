"""
Polls every agent on a schedule and records what they report.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from uuid import UUID
from weakref import WeakValueDictionary

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import Node
from virtbyte_backend.services.nodes import NodeService
from virtbyte_backend.services.operations_ha import ClusterHaService
from virtbyte_contracts.agent import CAPABILITY_DOMAIN_OBSERVATION
from virtbyte_contracts.observation import NodeObservation, ObservedVm

__all__ = ["AgentObserver", "Collector", "CollectorCallbacks", "CollectorOptions"]

LOGGER = logging.getLogger(__name__)


class AgentObserver(Protocol):
    """
    Whatever can ask an agent for an observation.
    """

    async def observe(self, endpoint: str, *, pin: bytes) -> NodeObservation:
        """
        Ask the agent at ``endpoint`` for a fresh observation.

        :param endpoint: the agent's origin.
        :param pin: the SHA-256 of the certificate the agent must present.
        :raises AgentError: if the agent cannot be trusted or reached.
        """
        ...


@runtime_checkable
class DomainObserver(Protocol):
    """
    Optional agent capability for targeted domain observations.
    """

    async def observe_domain(self, address: AgentAddress, domain_uuid: UUID) -> ObservedVm:
        """
        Read a domain directly from its agent.

        :param address: Pinned agent origin.
        :param domain_uuid: Libvirt identity.
        :return: Current domain state.
        """
        ...


@dataclass(frozen=True, slots=True)
class CollectorOptions:
    """
    Timing, freshness and concurrency of a periodic host poll.
    """

    policy: FreshnessPolicy
    clock: Clock
    interval: float
    concurrency: int
    backend_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CollectorCallbacks:
    """
    Optional housekeeping and per-node observation callbacks.
    """

    housekeeping: Callable[[], Awaitable[object]] | None = None
    after_poll: Callable[[UUID], Awaitable[object]] | None = None


class Collector:
    """
    Calls each non-revoked node's agent and stores the result.

    A node that cannot be reached keeps its last observation; its age, not an error
    here, is what turns it suspect and then offline.
    """

    def __init__(
        self,
        database: Database,
        agents: AgentObserver,
        options: CollectorOptions,
        callbacks: CollectorCallbacks | None = None,
    ) -> None:
        """
        Create the collector.

        :param database: where observations are stored.
        :param agents: agent observation client.
        :param options: polling options.
        :param callbacks: optional housekeeping and observation callbacks.
        """
        callbacks = callbacks or CollectorCallbacks()

        self._database = database
        self._policy = options.policy
        self._clock = options.clock
        self._agents = agents
        self._backend_id = options.backend_id

        self._interval = options.interval
        self._housekeeping = callbacks.housekeeping
        self._after_poll = callbacks.after_poll
        self._slots = asyncio.Semaphore(options.concurrency)

        self._node_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """
        Begin polling in the background.
        """
        self._task = asyncio.create_task(self._run(), name="virtbyte-collector")

    async def stop(self) -> None:
        """
        Stop polling and wait for the current round to be cancelled.
        """
        if self._task is None:
            return

        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task

        self._task = None

    async def poll_once(self) -> None:
        """
        Poll every active node once, concurrently but bounded.
        """
        async with self._nodes() as service:
            nodes = await service.active_nodes()

        await asyncio.gather(*(self._poll(node) for node in nodes))

    async def poll_node(self, node_id: UUID) -> bool:
        """
        Immediately poll a single active node when leadership allows, returning whether it ran.

        :param node_id: target host node UUID.
        """
        if not await self._holds_leadership():
            return False

        async with self._nodes() as service:
            node = await service.active_node(node_id)

        if node is None:
            return False

        await self._poll(node)
        return True

    async def poll_domain(self, node_id: UUID, domain_uuid: UUID) -> bool:
        """
        Reconcile one domain after a lifecycle event when its agent supports it.

        :param node_id: Enrolled node.
        :param domain_uuid: Libvirt domain identity.
        :return: Whether a targeted refresh succeeded.
        """
        if not isinstance(self._agents, DomainObserver) or not await self._holds_leadership():
            return False

        async with self._nodes() as service:
            node = await service.active_node(node_id)

        if node is None or CAPABILITY_DOMAIN_OBSERVATION not in node.capabilities:
            return False

        lock = self._node_locks.setdefault(node_id, asyncio.Lock())
        async with lock, self._slots:
            try:
                observed = await self._agents.observe_domain(
                    AgentAddress(node.endpoint, node.certificate_sha256), domain_uuid
                )
            except AgentError:
                return False

            if observed.uuid != domain_uuid:
                return False

            async with self._nodes() as service:
                return await service.record_domain_observation(node_id, observed)

    async def _run(self) -> None:
        """
        Poll forever, surviving a failed round.
        """
        # layout-while: The collector repeats until task cancellation.
        while True:
            try:
                if await self._holds_leadership():
                    await self.poll_once()
                    if self._housekeeping is not None:
                        await self._housekeeping()
            except Exception:
                # A round must never kill the loop: log it and try again next time.
                LOGGER.exception("polling round failed")

            await asyncio.sleep(self._interval)

    async def _holds_leadership(self) -> bool:
        """
        Acquire or renew the shared HA lease for polling when running multi-replica.
        """
        if self._backend_id is None:
            return True

        async with self._database.transaction() as session:
            ha = ClusterHaService(session, self._clock, self._backend_id, console_secret=None)
            return await ha.try_acquire_leader("collector")

    async def _poll(self, node: Node) -> None:
        """
        Poll one node and record the outcome.

        :param node: the node to call.
        """
        lock = self._node_locks.setdefault(node.id, asyncio.Lock())
        async with lock, self._slots:
            try:
                observation = await self._agents.observe(node.endpoint, pin=node.certificate_sha256)
            except AgentError as error:
                await self._record_failure(node, str(error))
                return

            async with self._nodes() as service:
                await service.record_observation(node.id, observation)

        if self._after_poll is not None:
            await self._after_poll(node.id)

    async def _record_failure(self, node: Node, reason: str) -> None:
        """
        Store a failed poll.

        :param node: the node that did not answer.
        :param reason: why the call failed.
        """
        async with self._nodes() as service:
            await service.record_failure(node.id, reason)

    @asynccontextmanager
    async def _nodes(self) -> AsyncIterator[NodeService]:
        """
        Open a node service in a transaction of its own.

        :yields: The node service bound to the active transaction.
        """
        async with self._database.transaction() as session:
            yield NodeService(session, self._policy, self._clock)
