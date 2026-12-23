"""
Hypervisor live event watcher, debounced node refresh, and tenant-isolated SSE stream tests.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, Backend, LocalBackend

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
from virtbyte_backend.models import DEFAULT_PROJECT_ID
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_contracts.events import HypervisorEvent


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def close_buffered_stream(bus: LiveEventBus) -> None:
    # ASGITransport buffers streaming responses until the producer closes.
    async with asyncio.timeout(2):
        while not bus._subscribers:
            await asyncio.sleep(0.001)

    bus.close()


async def test_event_watcher_enriches_project_and_coalesces_node_refresh(world: World) -> None:
    await world.libvirt.start_domain(world.guest)
    created = await world.local.post(f"/api/v1/projects/{PROJECT}/vms", adopt_body(world), key())
    assert created.status_code == 202
    vm_id = UUID(created.json()["vm_id"])

    refreshed_nodes: list[UUID] = []

    class RecordingRefresher:
        async def poll_node(self, node_id: UUID) -> bool:
            refreshed_nodes.append(node_id)
            return True

    @asynccontextmanager
    async def empty_stream(
        endpoint: str, *, pin: bytes, after_seq: int = 0
    ) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
        _ = (endpoint, pin, after_seq)

        async def _empty() -> AsyncIterator[HypervisorEvent]:
            events: tuple[HypervisorEvent, ...] = ()
            for event in events:
                yield event

        yield _empty()

    class StubStreamer:
        stream_events = staticmethod(empty_stream)

    watcher = HypervisorEventWatcher(
        world.local.services.database,
        StubStreamer(),
        world.local.services.live_events,
        EventWatcherOptions(refresher=RecordingRefresher(), refresh_debounce_seconds=0.02),
    )

    node = await world.local.services.nodes.get_node(world.node_id)
    cluster_id = node.summary.cluster_id

    notice_managed = await watcher.ingest_node_event(
        node_id=world.node_id,
        cluster_id=cluster_id,
        event=HypervisorEvent(
            seq=1,
            occurred_at_unix_ms=2000,
            source="domain",
            kind="lifecycle",
            lifecycle="crashed",
            detail=1,
            domain_uuid=world.guest,
            domain_name="demo",
        ),
    )
    notice_unmanaged = await watcher.ingest_node_event(
        node_id=world.node_id,
        cluster_id=cluster_id,
        event=HypervisorEvent(
            seq=2,
            occurred_at_unix_ms=2001,
            source="domain",
            kind="lifecycle",
            lifecycle="started",
            detail=0,
            domain_uuid=uuid4(),
            domain_name="host-only",
        ),
    )
    await asyncio.sleep(0.06)
    await watcher.stop()

    assert notice_managed.project_id == PROJECT and notice_managed.vm_id == vm_id
    assert notice_unmanaged.project_id is None and notice_unmanaged.vm_id is None
    # Two rapid urgent events coalesce into one debounced collector poll.
    assert refreshed_nodes == [world.node_id]

    admin_recent = await world.local.browser.get("/api/v1/events/recent")
    assert admin_recent.status_code == 200
    assert len(admin_recent.json()) == 2

    close = asyncio.create_task(close_buffered_stream(world.local.services.live_events))
    admin_stream_lines: list[str] = []
    async with world.local.browser.stream("GET", "/api/v1/events/stream", params={"replay": 2}) as resp:
        assert resp.status_code == 200
        async for line in resp.aiter_lines():
            if line.startswith("data:"):
                admin_stream_lines.append(line)
                if len(admin_stream_lines) == 2:
                    break

    await close
    assert len(admin_stream_lines) == 2


async def test_live_events_enforce_project_isolation_and_admin_scope(backend: Backend) -> None:
    admin_browser = backend.browser()
    viewer = backend.browser()
    try:
        await backend.sign_in(admin_browser, subject="live-admin", name="Admin")
        admin_id = next(u.id for u in await backend.services.identity.list_users() if u.subject == "live-admin")
        await backend.services.identity.set_user(admin_id, platform_admin=True, disabled=False, actor="test")
        await backend.sign_in(admin_browser, subject="live-admin", name="Admin")
        await backend.sign_in(viewer, subject="live-viewer", name="Viewer")

        csrf = (await admin_browser.get("/auth/session")).json()["csrf_token"]
        created_proj = await admin_browser.post(
            "/api/v1/projects",
            headers={"x-csrf-token": csrf, "origin": ORIGIN},
            json={"name": "tenant-b"},
        )
        assert created_proj.status_code == 201
        other_project_id = UUID(created_proj.json()["id"])

        node_id = uuid4()
        cluster_id = uuid4()
        vm_a = uuid4()
        vm_b = uuid4()

        backend.services.live_events.publish(
            LiveEventNotice(
                seq=0,
                occurred_at_unix_ms=1000,
                source="domain",
                kind="lifecycle",
                lifecycle="crashed",
                node_id=node_id,
                cluster_id=cluster_id,
                project_id=DEFAULT_PROJECT_ID,
                vm_id=vm_a,
                domain_name="vm-a",
            )
        )
        backend.services.live_events.publish(
            LiveEventNotice(
                seq=0,
                occurred_at_unix_ms=1001,
                source="domain",
                kind="lifecycle",
                lifecycle="started",
                node_id=node_id,
                cluster_id=cluster_id,
                project_id=other_project_id,
                vm_id=vm_b,
                domain_name="vm-b",
            )
        )
        backend.services.live_events.publish(
            LiveEventNotice(
                seq=0,
                occurred_at_unix_ms=1002,
                source="domain",
                kind="lifecycle",
                lifecycle="started",
                node_id=node_id,
                cluster_id=cluster_id,
                project_id=None,
                vm_id=None,
                domain_name="unmanaged",
            )
        )

        admin_global = await admin_browser.get("/api/v1/events/recent")
        assert admin_global.status_code == 200 and len(admin_global.json()) == 3

        user = next(u for u in await backend.services.identity.list_users() if u.subject == "live-viewer")
        await backend.services.identity.set_member(
            user.id, other_project_id, MembershipAssignment(ROLE_VIEWER_ID), actor="t"
        )

        assert (await viewer.get("/api/v1/events/recent")).status_code == 403
        assert (await viewer.get("/api/v1/events/stream")).status_code == 403
        assert (await viewer.get(f"/api/v1/projects/{DEFAULT_PROJECT_ID}/events/recent")).status_code == 404

        own_recent = await viewer.get(f"/api/v1/projects/{other_project_id}/events/recent")
        assert own_recent.status_code == 200
        assert [item["vm_id"] for item in own_recent.json()] == [str(vm_b)]

        close = asyncio.create_task(close_buffered_stream(backend.services.live_events))
        own_sse: list[str] = []
        async with viewer.stream(
            "GET", f"/api/v1/projects/{other_project_id}/events/stream", params={"replay": 5}
        ) as sse:
            assert sse.status_code == 200
            async for line in sse.aiter_lines():
                if line.startswith("data:"):
                    own_sse.append(line)
                    break

        await close
        assert len(own_sse) == 1 and str(vm_b) in own_sse[0] and str(vm_a) not in own_sse[0]
    finally:
        await admin_browser.aclose()
        await viewer.aclose()
