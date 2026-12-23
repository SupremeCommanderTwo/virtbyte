"""
Live libvirt domain event hub with bounded ring buffer and async subscriber fan-out.
"""

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient, DomainEventKind, Event
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NotSupportedError
from libvirtpy.rpc.subscription import AsyncSubscription

from virtbyte_contracts.events import DEFAULT_EVENT_CURSOR, DEFAULT_EVENT_LIMIT, HypervisorEvent, HypervisorEventFeed

__all__ = [
    "MAX_EVENT_HISTORY",
    "MAX_SUBSCRIBERS",
    "MAX_SUBSCRIBER_QUEUE",
    "HypervisorEventHub",
    "TooManySubscribersError",
]

LOGGER = logging.getLogger(__name__)
MAX_EVENT_HISTORY: Final[int] = 2048
MAX_SUBSCRIBERS: Final[int] = 32
MAX_SUBSCRIBER_QUEUE: Final[int] = 256
RECONNECT_DELAYS_SECONDS: Final[tuple[float, ...]] = (1.0, 2.0, 5.0)
SUBSCRIBED_DOMAIN_KINDS: tuple[DomainEventKind, ...] = (
    DomainEventKind.LIFECYCLE,
    DomainEventKind.REBOOT,
    DomainEventKind.PMSUSPEND,
    DomainEventKind.PMWAKEUP,
    DomainEventKind.AGENT_LIFECYCLE,
    DomainEventKind.DEVICE_ADDED,
    DomainEventKind.DEVICE_REMOVED,
)


class TooManySubscribersError(RuntimeError):
    """
    Raised when the agent event stream has reached its bounded subscriber limit.
    """


class HypervisorEventHub:
    """
    Maintains a persistent ``client.events()`` subscription and fans out events to callers.
    """

    def __init__(self, client: AsyncLibvirtClient) -> None:
        """
        Create the event hub over ``client``.

        :param client: connected async libvirt client.
        """
        self._client = client
        self._history: deque[HypervisorEvent] = deque(maxlen=MAX_EVENT_HISTORY)
        self._subscribers: set[asyncio.Queue[HypervisorEvent | None]] = set()
        self._domain_waiters: dict[UUID, set[asyncio.Event]] = {}

        self._next_seq = 1
        self._dropped = 0
        self._supported = False
        self._closed = False
        self._task: asyncio.Task[None] | None = None

    @property
    def supported(self) -> bool:
        """
        Whether the underlying libvirt transport supports async domain event subscriptions.
        """
        return self._supported

    async def start(self) -> None:
        """
        Probe and start the background libvirt event subscription if supported.
        """
        if self._task is not None or self._closed:
            return

        initial = await self._open_subscription()
        if initial is None:
            self._supported = False
            return

        self._supported = True
        self._task = asyncio.create_task(self._run(initial), name="virtbyte-agent-events")

    async def stop(self) -> None:
        """
        Stop background subscription and close any active subscriber queues.
        """
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

        for queue in list(self._subscribers):
            _push_nowait(queue, None)

        self._subscribers.clear()

    def record(self, event: HypervisorEvent) -> HypervisorEvent:
        """
        Assign a monotonic sequence id, append to bounded history, and notify subscribers.

        :param event: normalized hypervisor event to publish.
        """
        seq = self._next_seq
        self._next_seq += 1

        stored = event.model_copy(update={"seq": seq})
        self._history.append(stored)
        if stored.domain_uuid is not None and stored.kind == "lifecycle":
            for waiter in self._domain_waiters.get(stored.domain_uuid, ()):
                waiter.set()

        for queue in list(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                self._dropped += 1
            queue.put_nowait(stored)

        return stored

    async def wait_for_domain_change(self, domain: UUID, wait_seconds: float) -> None:
        """
        Wake on a lifecycle event for the requested domain or a bounded fallback timeout.

        :param domain: Domain UUID to watch.
        :param wait_seconds: Maximum wait before checking actual domain state again.
        """
        event = asyncio.Event()
        waiters = self._domain_waiters.setdefault(domain, set())
        waiters.add(event)
        try:
            with suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), wait_seconds)
        finally:
            waiters.discard(event)
            if not waiters:
                self._domain_waiters.pop(domain, None)

    def record_libvirt(self, raw: Event) -> HypervisorEvent:
        """
        Translate a ``libvirtpy.client.Event`` into a contract event and publish it.

        :param raw: event yielded by ``AsyncSubscription``.
        """
        return self.record(_translate_event(raw, occurred_at_unix_ms=int(time.time() * 1000)))

    def since(self, after_seq: int = DEFAULT_EVENT_CURSOR, *, limit: int = DEFAULT_EVENT_LIMIT) -> HypervisorEventFeed:
        """
        Return buffered events strictly after ``after_seq`` up to ``limit``.

        :param after_seq: last sequence cursor already consumed by the caller.
        :param limit: maximum events to include in this slice.
        :return: Buffered events strictly after ``after_seq`` up to ``limit``.
        """
        capped = max(1, min(limit, MAX_EVENT_HISTORY))
        items = [event for event in self._history if event.seq > after_seq][:capped]
        tail_seq = items[-1].seq if items else self._next_seq - 1

        return HypervisorEventFeed(events=items, next_seq=tail_seq, dropped=self._dropped)

    @asynccontextmanager
    async def subscribe(self, after_seq: int = DEFAULT_EVENT_CURSOR) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
        """
        Stream catch-up events after ``after_seq`` followed by live events until disconnect or shutdown.

        :param after_seq: last sequence cursor already seen by the caller.
        :raises TooManySubscribersError: when subscriber capacity is exhausted.
        :yields: An iterator delivering hypervisor events until the subscription closes.
        """
        if len(self._subscribers) >= MAX_SUBSCRIBERS:
            raise TooManySubscribersError("event subscriber limit reached")

        queue: asyncio.Queue[HypervisorEvent | None] = asyncio.Queue(maxsize=MAX_SUBSCRIBER_QUEUE)
        backlog = [event for event in self._history if event.seq > after_seq]
        self._subscribers.add(queue)

        async def _iterate() -> AsyncIterator[HypervisorEvent]:
            """
            Yield the next item from the active stream.

            :yields: A hypervisor event in stream order.
            """
            last_sent = after_seq
            try:
                for cached in backlog:
                    last_sent = cached.seq
                    yield cached

                # layout-while: The subscriber queue receives events until the hub closes.
                while not self._closed:
                    item = await queue.get()
                    if item is None:
                        break
                    if item.seq <= last_sent:
                        continue

                    last_sent = item.seq
                    yield item
            finally:
                self._subscribers.discard(queue)

        try:
            yield _iterate()
        finally:
            self._subscribers.discard(queue)

    async def _open_subscription(self) -> AsyncSubscription | None:
        """
        Open one libvirt domain event subscription, returning ``None`` when unsupported.
        """
        try:
            return await self._client.events("domain", kinds=SUBSCRIBED_DOMAIN_KINDS)
        except NotSupportedError:
            return None

    async def _run(self, initial: AsyncSubscription) -> None:
        """
        Consume events from libvirt with bounded reconnect backoff on connection loss.

        :param initial: already-opened subscription from :meth:`start`.
        """
        subscription: AsyncSubscription | None = initial
        attempt = 0

        # layout-while: Reconnect until the hub closes, using bounded backoff.
        while not self._closed:
            if subscription is None:
                delay = RECONNECT_DELAYS_SECONDS[min(attempt, len(RECONNECT_DELAYS_SECONDS) - 1)]
                await asyncio.sleep(delay)
                attempt += 1

                try:
                    subscription = await self._open_subscription()
                except (LibvirtPyError, OSError) as error:
                    LOGGER.warning("libvirt event subscribe failed: %s", error)
                    continue

                if subscription is None:
                    self._supported = False
                    return

            if await self._consume_subscription(subscription):
                attempt = 0

            subscription = None

    async def _consume_subscription(self, subscription: AsyncSubscription) -> bool:
        """
        Consume one subscription and collect its dropped-event count.

        :param subscription: the opened libvirt subscription.
        :return: whether entering the subscription succeeded.
        """
        entered = False
        try:
            async with subscription:
                entered = True
                async for raw in subscription:
                    if self._closed:
                        break

                    self.record_libvirt(raw)
        except (LibvirtPyError, OSError, StopAsyncIteration) as error:
            LOGGER.warning("libvirt event stream disconnected: %s", error)
        finally:
            dropped_delta = getattr(subscription, "dropped", 0)
            if isinstance(dropped_delta, int) and dropped_delta > 0:
                self._dropped += dropped_delta

        return entered


def _translate_event(raw: Event, *, occurred_at_unix_ms: int) -> HypervisorEvent:
    """
    Convert a raw ``libvirtpy`` event into a validated contract ``HypervisorEvent``.

    :param raw: event returned by libvirt.
    :param occurred_at_unix_ms: timestamp in UTC milliseconds.
    """
    lifecycle_name: str | None = None
    detail: int | None = None

    if raw.lifecycle is not None:
        lifecycle_enum, detail = raw.lifecycle
        lifecycle_name = lifecycle_enum.name.lower()

    domain_uuid: UUID | None = None
    if raw.uuid:
        with suppress(ValueError):
            domain_uuid = UUID(raw.uuid)

    return HypervisorEvent(
        occurred_at_unix_ms=occurred_at_unix_ms,
        source=raw.source[:32] or "domain",
        kind=raw.kind[:64] or "unknown",
        lifecycle=lifecycle_name,
        detail=detail,
        domain_uuid=domain_uuid,
        domain_name=raw.name[:256] if raw.name else None,
    )


def _push_nowait(queue: asyncio.Queue[HypervisorEvent | None], item: HypervisorEvent | None) -> None:
    """
    Enqueue an item without blocking, dropping oldest entry if full.

    :param queue: subscriber event queue.
    :param item: event payload or ``None`` shutdown sentinel.
    """
    if queue.full():
        with suppress(asyncio.QueueEmpty):
            queue.get_nowait()

    queue.put_nowait(item)
