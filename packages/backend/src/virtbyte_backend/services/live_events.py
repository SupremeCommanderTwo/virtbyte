"""
In-process bounded pub/sub hub broadcasting live hypervisor events to SSE browser streams.
"""

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from virtbyte_backend.schemas.live_events import LiveEventNotice

__all__ = [
    "MAX_RECENT_LIVE_EVENTS",
    "MAX_SUBSCRIBERS",
    "MAX_SUBSCRIBER_QUEUE",
    "LiveEventBus",
    "TooManyEventSubscribersError",
]

MAX_RECENT_LIVE_EVENTS: Final[int] = 512
MAX_SUBSCRIBERS: Final[int] = 128
MAX_SUBSCRIBER_QUEUE: Final[int] = 256

DEFAULT_RECENT_LIMIT: Final = 50
DEFAULT_SUBSCRIBE_REPLAY: Final = 20


class TooManyEventSubscribersError(RuntimeError):
    """
    Raised when connected browser live-event stream slots are exhausted.
    """


@dataclass(frozen=True, slots=True)
class _Subscriber:
    """
    One active filtered subscriber queue.
    """

    project_id: UUID | None
    admin: bool
    queue: asyncio.Queue[LiveEventNotice | None]


class LiveEventBus:
    """
    Bounded in-memory fan-out bus for tenant-isolated SSE hypervisor event delivery.
    """

    def __init__(self) -> None:
        """
        Initialize empty ring buffer and subscriber set.
        """
        self._history: deque[LiveEventNotice] = deque(maxlen=MAX_RECENT_LIVE_EVENTS)
        self._subscribers: set[_Subscriber] = set()
        self._next_seq = 1
        self._closed = False

    def publish(self, notice: LiveEventNotice) -> LiveEventNotice:
        """
        Record ``notice`` with a monotonic control-plane sequence id and fan it out.

        :param notice: event notification to deliver to matching subscribers.
        """
        seq = self._next_seq
        self._next_seq += 1

        stamped = notice.model_copy(update={"seq": seq})
        self._history.append(stamped)
        for subscriber in list(self._subscribers):
            if not _matches(stamped, project_id=subscriber.project_id, admin=subscriber.admin):
                continue

            if subscriber.queue.full():
                with suppress(asyncio.QueueEmpty):
                    subscriber.queue.get_nowait()

            subscriber.queue.put_nowait(stamped)

        return stamped

    def recent(
        self, *, project_id: UUID | None, admin: bool, limit: int = DEFAULT_RECENT_LIMIT
    ) -> list[LiveEventNotice]:
        """
        Return recent matching notifications newest-first, capped at ``limit``.

        :param project_id: optional project scope filter.
        :param admin: whether caller holds platform-admin scope when ``project_id`` is ``None``.
        :param limit: maximum notices to return.
        :return: Recent matching notifications newest-first, capped at ``limit``.
        """
        capped = max(1, min(limit, MAX_RECENT_LIVE_EVENTS))
        matching = [item for item in self._history if _matches(item, project_id=project_id, admin=admin)]
        return list(reversed(matching[-capped:]))

    def close(self) -> None:
        """
        Signal all active subscribers to end cleanly during server shutdown.
        """
        self._closed = True
        for subscriber in list(self._subscribers):
            if subscriber.queue.full():
                with suppress(asyncio.QueueEmpty):
                    subscriber.queue.get_nowait()

            subscriber.queue.put_nowait(None)

        self._subscribers.clear()

    @asynccontextmanager
    async def subscribe(
        self,
        *,
        project_id: UUID | None,
        admin: bool,
        replay: int = DEFAULT_SUBSCRIBE_REPLAY,
    ) -> AsyncIterator[AsyncIterator[LiveEventNotice]]:
        """
        Subscribe to recent replay and subsequent matching live notifications.

        :param project_id: project scope, or ``None`` for cluster-wide admin feed.
        :param admin: whether the caller has platform-admin privileges.
        :param replay: max buffered notifications to emit before live tailing.
        :raises TooManyEventSubscribersError: when concurrent subscriber cap is reached.
        :yields: An iterator delivering authorized live event notices.
        """
        if len(self._subscribers) >= MAX_SUBSCRIBERS:
            raise TooManyEventSubscribersError("too many active event subscribers")

        backlog = [item for item in self._history if _matches(item, project_id=project_id, admin=admin)][
            -max(0, replay) :
        ]
        subscriber = _Subscriber(
            project_id=project_id,
            admin=admin,
            queue=asyncio.Queue(maxsize=MAX_SUBSCRIBER_QUEUE),
        )
        self._subscribers.add(subscriber)

        async def _iterate() -> AsyncIterator[LiveEventNotice]:
            """
            Yield the next item from the active stream.

            :yields: A queued or live event notice in sequence order.
            """
            last_seq = 0
            try:
                for item in backlog:
                    last_seq = item.seq
                    yield item

                # layout-while: Read newly arriving events until the bus is closed.
                while not self._closed:
                    live_item = await subscriber.queue.get()
                    if live_item is None:
                        break

                    if live_item.seq <= last_seq:
                        continue

                    last_seq = live_item.seq
                    yield live_item
            finally:
                self._subscribers.discard(subscriber)

        try:
            yield _iterate()
        finally:
            self._subscribers.discard(subscriber)


def _matches(notice: LiveEventNotice, *, project_id: UUID | None, admin: bool) -> bool:
    """
    Enforce tenant isolation on outgoing live notifications.

    :param notice: candidate notification.
    :param project_id: requested project filter.
    :param admin: whether caller has platform-admin scope.
    """
    if project_id is not None:
        return notice.project_id == project_id

    return admin
