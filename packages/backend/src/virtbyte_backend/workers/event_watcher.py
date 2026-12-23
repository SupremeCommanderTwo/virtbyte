"""
Maintains real-time hypervisor event streams from capable host agents to drive instant refreshes and live UI feeds.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from virtbyte_backend.db import Database
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_contracts.agent import CAPABILITY_EVENTS
from virtbyte_contracts.events import DEFAULT_EVENT_CURSOR, HypervisorEvent

__all__ = ["URGENT_EVENT_KINDS", "EventStreamer", "EventWatcherOptions", "HypervisorEventWatcher", "NodeRefresher"]

LOGGER = logging.getLogger(__name__)
RECONNECT_BACKOFF_SECONDS: Final[tuple[float, ...]] = (1.0, 2.0, 5.0)
REFRESH_DEBOUNCE_SECONDS: Final[float] = 0.2
MAX_CURSOR_TRACKING: Final[int] = 4096
URGENT_EVENT_KINDS: Final[frozenset[str]] = frozenset(
    {
        "agent_lifecycle",
        "device_added",
        "device_removed",
        "lifecycle",
        "pmsuspend",
        "pmwakeup",
        "reboot",
    }
)


class EventStreamer(Protocol):
    """
    Agent client capability required to subscribe to real-time hypervisor events.
    """

    def stream_events(
        self, endpoint: str, *, pin: bytes, after_seq: int = DEFAULT_EVENT_CURSOR
    ) -> AbstractAsyncContextManager[AsyncIterator[HypervisorEvent]]:
        """
        Open a pinned mTLS SSE stream of hypervisor events from an agent.

        :param endpoint: agent HTTPS origin.
        :param pin: SHA-256 certificate pin.
        :param after_seq: last sequence cursor seen.
        """
        ...


class NodeRefresher(Protocol):
    """
    Collector callback to trigger an immediate observation & reconciliation pass for one node.
    """

    async def poll_node(self, node_id: UUID) -> bool:
        """
        Poll ``node_id`` immediately.

        :param node_id: node UUID to poll.
        """
        ...


@runtime_checkable
class DomainRefresher(Protocol):
    """
    Optional incremental refresh of a single VM after a hypervisor event.
    """

    async def poll_domain(self, node_id: UUID, domain_uuid: UUID) -> bool:
        """
        Refresh one domain from its hosting agent.

        :param node_id: Node identity.
        :param domain_uuid: Libvirt domain identity.
        :return: Whether a targeted refresh succeeded.
        """
        ...


@dataclass(frozen=True, slots=True)
class EventWatcherOptions:
    """
    Event stream reconciliation cadence and optional debounced node refresh.
    """

    refresher: NodeRefresher | None = None
    sync_interval: float = 5.0
    refresh_debounce_seconds: float = REFRESH_DEBOUNCE_SECONDS


class HypervisorEventWatcher:
    """
    Maintains one bounded mTLS SSE listener per event-capable active node.
    """

    def __init__(
        self,
        database: Database,
        agents: EventStreamer,
        live_events: LiveEventBus,
        options: EventWatcherOptions | None = None,
    ) -> None:
        """
        Create the watcher.

        :param database: database for node discovery and VM project resolution.
        :param agents: mTLS event stream client.
        :param live_events: in-memory fan-out bus.
        :param options: reconciliation and refresh options.
        """
        options = options or EventWatcherOptions()
        self._database = database
        self._agents = agents
        self._live_events = live_events
        self._refresher = options.refresher

        self._sync_interval = options.sync_interval
        self._refresh_debounce = options.refresh_debounce_seconds

        self._closed = asyncio.Event()
        self._supervisor: asyncio.Task[None] | None = None
        self._streams: dict[UUID, asyncio.Task[None]] = {}
        self._cursors: dict[UUID, int] = {}

        self._pending_refresh: dict[UUID, asyncio.Task[None]] = {}
        self._pending_notices: dict[UUID, dict[UUID | None, LiveEventNotice]] = {}

    def start(self) -> None:
        """
        Start background supervision of per-node agent event streams.
        """
        if self._supervisor is not None:
            return

        self._closed.clear()
        self._supervisor = asyncio.create_task(self._supervise(), name="virtbyte-event-watcher")

    async def stop(self) -> None:
        """
        Cancel supervisor, stream tasks, and pending debounced refreshes cleanly.
        """
        self._closed.set()
        tasks = list(self._streams.values()) + list(self._pending_refresh.values())
        if self._supervisor is not None:
            tasks.append(self._supervisor)
            self._supervisor = None

        for task in tasks:
            task.cancel()

        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task

        self._streams.clear()
        self._pending_refresh.clear()
        self._pending_notices.clear()

    async def reconcile_streams(self) -> None:
        """
        Start streams for active nodes advertising ``CAPABILITY_EVENTS`` and stop obsolete ones.
        """
        async with self._database.transaction() as session:
            nodes = await NodeRepository(session).active()

        capable = {node.id: node for node in nodes if CAPABILITY_EVENTS in (node.capabilities or ())}
        for node_id in list(self._streams):
            task = self._streams[node_id]
            if node_id not in capable or task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

                self._streams.pop(node_id, None)

        for node_id, node in capable.items():
            if node_id not in self._streams and not self._closed.is_set():
                self._streams[node_id] = asyncio.create_task(
                    self._watch_node(node.id, node.cluster_id, node.endpoint, node.certificate_sha256),
                    name=f"virtbyte-events-{node_id}",
                )

    async def ingest_node_event(
        self,
        *,
        node_id: UUID,
        cluster_id: UUID,
        event: HypervisorEvent,
        refresh: bool = True,
    ) -> LiveEventNotice:
        """
        Enrich one agent event with managed VM project ownership, publish to browsers, and trigger node refresh.

        :param node_id: originating host node UUID.
        :param cluster_id: host cluster UUID.
        :param event: normalized hypervisor event from the agent stream.
        :param refresh: whether to trigger a debounced immediate collector poll when urgent.
        """
        vm_id: UUID | None = None
        project_id: UUID | None = None

        if event.domain_uuid is not None:
            async with self._database.transaction() as session:
                owner = await ManagedVmRepository(session).owner_on_node(node_id, event.domain_uuid)

            if owner is not None:
                vm_id, project_id = owner

        notice = self._live_events.publish(
            LiveEventNotice(
                seq=0,
                occurred_at_unix_ms=event.occurred_at_unix_ms,
                source=event.source,
                kind=event.kind,
                lifecycle=event.lifecycle,
                detail=event.detail,
                node_id=node_id,
                cluster_id=cluster_id,
                project_id=project_id,
                vm_id=vm_id,
                domain_uuid=event.domain_uuid,
                domain_name=event.domain_name,
            )
        )

        should_refresh = refresh and event.kind in URGENT_EVENT_KINDS
        if should_refresh and self._refresher is not None:
            self._schedule_refresh(notice)

        return notice

    async def _supervise(self) -> None:
        """
        Periodically align per-node stream tasks with active enrolled nodes.
        """
        # layout-while: Periodically reconcile stream subscriptions until shutdown.
        while not self._closed.is_set():
            try:
                await self.reconcile_streams()
            except Exception:
                LOGGER.exception("failed reconciling hypervisor event watcher streams")

            await asyncio.sleep(self._sync_interval)

    async def _watch_node(self, node_id: UUID, cluster_id: UUID, endpoint: str, pin: bytes) -> None:
        """
        Consume SSE events from one agent over pinned mTLS until canceled or removed.

        :param node_id: node UUID.
        :param cluster_id: node's cluster UUID.
        :param endpoint: agent HTTPS origin.
        :param pin: SHA-256 certificate pin.
        """
        attempt = 0
        # layout-while: Reconnect to the live event stream until shutdown.
        while not self._closed.is_set():
            if len(self._cursors) > MAX_CURSOR_TRACKING:
                self._cursors.clear()

            after_seq = self._cursors.get(node_id, 0)
            try:
                async with self._agents.stream_events(endpoint, pin=pin, after_seq=after_seq) as stream:
                    attempt = 0
                    await self._consume_node_events(node_id, cluster_id, stream)
            except (AgentError, OSError) as error:
                LOGGER.debug("hypervisor event stream ended for node %s: %s", node_id, error)

            if self._closed.is_set():
                return

            delay = RECONNECT_BACKOFF_SECONDS[min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
            attempt += 1
            await asyncio.sleep(delay)

    async def _consume_node_events(
        self, node_id: UUID, cluster_id: UUID, stream: AsyncIterator[HypervisorEvent]
    ) -> None:
        """
        Advance the node cursor and ingest each event until shutdown.

        :param node_id: host node UUID.
        :param cluster_id: node's cluster UUID.
        :param stream: open hypervisor event stream.
        """
        async for event in stream:
            if self._closed.is_set():
                return

            if event.seq > 0:
                self._cursors[node_id] = event.seq

            await self.ingest_node_event(node_id=node_id, cluster_id=cluster_id, event=event)

    def _schedule_refresh(self, notice: LiveEventNotice) -> None:
        """
        Coalesce events on the same node and retain events arriving during a refresh.

        :param notice: Hypervisor event to reconcile.
        """
        node_id = notice.node_id
        pending = self._pending_notices.setdefault(node_id, {})
        pending[notice.domain_uuid] = notice
        existing = self._pending_refresh.get(node_id)
        if existing is None or existing.done():
            self._pending_refresh[node_id] = asyncio.create_task(self._refresh_node(node_id))

    async def _refresh_node(self, node_id: UUID) -> None:
        """
        Process debounced event batches, including any events arriving mid-refresh.

        :param node_id: Node with pending events.
        """
        try:
            # layout-while: Consume fresh event batches until no refresh is pending.
            while not self._closed.is_set() and self._pending_notices.get(node_id):
                await asyncio.sleep(self._refresh_debounce)
                notices = self._pending_notices.pop(node_id, {})
                await self._refresh_batch(node_id, list(notices.values()))
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("event-driven node refresh failed for %s", node_id)
        finally:
            self._pending_refresh.pop(node_id, None)

    async def _refresh_batch(self, node_id: UUID, notices: list[LiveEventNotice]) -> None:
        """
        Prefer a targeted read for managed domains and reconcile the node when required.

        :param node_id: Originating node.
        :param notices: Coalesced events from this node.
        """
        refresher = self._refresher
        if refresher is None:
            return

        unmanaged = any(notice.vm_id is None for notice in notices)
        if not isinstance(refresher, DomainRefresher) or unmanaged:
            await refresher.poll_node(node_id)
            return

        for notice in notices:
            domain = notice.domain_uuid
            refreshed = domain is not None and await refresher.poll_domain(node_id, domain)
            if not refreshed:
                await refresher.poll_node(node_id)
                return

            self._live_events.publish(notice.model_copy(update={"source": "observation", "kind": "domain.refreshed"}))
