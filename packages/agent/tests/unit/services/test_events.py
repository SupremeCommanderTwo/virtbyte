"""
Agent hypervisor event hub, libvirt event subscription, and SSE stream route tests.
"""

import asyncio
from contextlib import suppress
from types import TracebackType

import httpx
import pytest
from libvirtpy.client import AsyncLibvirtClient, DomainLifecycle, Event
from libvirtpy.xml.domain import Domain

from virtbyte_agent.main import create_app
from virtbyte_agent.services.events import MAX_SUBSCRIBERS, HypervisorEventHub
from virtbyte_contracts.agent import CAPABILITY_EVENTS, EVENTS_PATH, EVENTS_STREAM_PATH


class FakeLifecycleMsg:
    """
    Minimal libvirt event msg struct carrying ``event`` and ``detail``.
    """

    def __init__(self, event: int, detail: int) -> None:
        self.event = event
        self.detail = detail


class FakeEventData:
    """
    Minimal raw event data wrapper matching ``libvirtpy.client.Event.data``.
    """

    def __init__(self, event: int, detail: int) -> None:
        self.msg = FakeLifecycleMsg(event, detail)


class FakeSubscription:
    """
    Async event subscription stub yielding queued ``Event`` objects and closing cleanly.
    """

    def __init__(self, queue: asyncio.Queue[Event | None]) -> None:
        self._queue = queue
        self.dropped = 0
        self.closed = False

    async def __aenter__(self) -> FakeSubscription:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    def __aiter__(self) -> FakeSubscription:
        return self

    async def __anext__(self) -> Event:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration

        return item

    async def close(self) -> None:
        self.closed = True
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)


async def test_agent_advertises_events_capability_and_serves_feed_and_sse() -> None:
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    class EventLibvirt(AsyncLibvirtClient):
        def __init__(self) -> None:
            from libvirtpy.client.testing import AsyncFakeTransport

            super().__init__(AsyncFakeTransport())

        async def events(  # type: ignore[override]
            self,
            source: str = "domain",
            kinds: object = None,
            *,
            target: object = None,
            max_events: int = 100,
        ) -> FakeSubscription:
            _ = (source, kinds, target, max_events)
            return FakeSubscription(queue)

    client = EventLibvirt()
    dom = await client.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm-ev</name><memory unit='MiB'>256</memory>"
            "<vcpu>1</vcpu><os><type>hvm</type></os></domain>"
        )
    )

    async def open_client() -> AsyncLibvirtClient:
        return client

    app = create_app(open_client)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        obs = (await http.get("/v1/observation")).json()
        assert CAPABILITY_EVENTS in obs["capabilities"]

        queue.put_nowait(
            Event(
                source="domain",
                kind="lifecycle",
                name=dom.name,
                uuid=str(dom.uuid),
                callback_id=1,
                data=FakeEventData(int(DomainLifecycle.STARTED), 0),
            )
        )
        queue.put_nowait(
            Event(
                source="domain",
                kind="lifecycle",
                name=dom.name,
                uuid=str(dom.uuid),
                callback_id=1,
                data=FakeEventData(int(DomainLifecycle.CRASHED), 1),
            )
        )
        await asyncio.sleep(0.05)

        feed = (await http.get(EVENTS_PATH, params={"after_seq": 0})).json()
        assert len(feed["events"]) == 2
        assert feed["events"][0]["lifecycle"] == "started"
        assert feed["events"][1]["lifecycle"] == "crashed"
        assert feed["next_seq"] == 2

        incremental = (await http.get(EVENTS_PATH, params={"after_seq": 1})).json()
        assert len(incremental["events"]) == 1
        assert incremental["events"][0]["seq"] == 2

        async def close_buffered_stream() -> None:
            # ASGITransport buffers the response until its stream ends.
            async with asyncio.timeout(2):
                while not app.state.events._subscribers:
                    await asyncio.sleep(0.001)

            await app.state.events.stop()

        close = asyncio.create_task(close_buffered_stream())
        received: list[str] = []
        async with http.stream("GET", EVENTS_STREAM_PATH, params={"after_seq": 1}) as stream_resp:
            assert stream_resp.status_code == 200
            async for line in stream_resp.aiter_lines():
                if line.startswith("data:"):
                    received.append(line)
                    break

        await close
        assert len(received) == 1 and '"crashed"' in received[0]


async def test_agent_event_hub_caps_concurrent_subscribers() -> None:
    from contextlib import AsyncExitStack

    import pytest
    from libvirtpy.client.testing import AsyncFakeTransport

    from virtbyte_agent.services.events import TooManySubscribersError

    hub = HypervisorEventHub(AsyncLibvirtClient(AsyncFakeTransport()))
    await hub.start()
    assert not hub.supported

    async with AsyncExitStack() as stack:
        for _ in range(MAX_SUBSCRIBERS):
            await stack.enter_async_context(hub.subscribe(after_seq=0))

        with pytest.raises(TooManySubscribersError):
            async with hub.subscribe():
                pass

    await hub.stop()


async def test_agent_sse_heartbeat_preserves_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from fastapi import Request
    from libvirtpy.client.testing import AsyncFakeTransport

    from virtbyte_agent.routes import events
    from virtbyte_contracts.events import HypervisorEvent

    monkeypatch.setattr(events, "STREAM_HEARTBEAT_SECONDS", 0.01)
    hub = HypervisorEventHub(AsyncLibvirtClient(AsyncFakeTransport()))
    request = AsyncMock(spec=Request)
    request.is_disconnected.return_value = False
    response = await events.stream_events(request, hub)
    iterator = aiter(response.body_iterator)

    assert await anext(iterator) == b": keepalive\n\n"
    hub.record(HypervisorEvent(occurred_at_unix_ms=1, source="domain", kind="lifecycle"))
    notice = await asyncio.wait_for(anext(iterator), 1)
    assert isinstance(notice, bytes) and b"event: hypervisor" in notice
    await hub.stop()
    async for _ in iterator:
        pass
