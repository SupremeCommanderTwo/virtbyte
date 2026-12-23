"""
Unit tests for backend browser media proxy/access and datastore cluster SDRS services.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from websockets.exceptions import WebSocketException

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    ConsoleRefusedError,
    DatastoreClusterConflictError,
    DatastoreClusterNotFoundError,
    HostPoolNotFoundError,
    StoragePolicyNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    Cluster,
    ManagedVm,
    Node,
    OperationTask,
    Project,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.storage_clusters import (
    DatastoreClusterCreate,
    DatastoreMemberUpsert,
    StorageAffinityRuleCreate,
)
from virtbyte_backend.services import browser_media as bm_mod
from virtbyte_backend.services.browser_media import MediaAccess, MediaProxy, MediaRequest, MediaTarget
from virtbyte_backend.services.storage_ops.clusters import DatastoreClusterService
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.browser_media import CAPABILITY_BROWSER_ISO, CAPABILITY_BROWSER_ISO_BOOT, MediaGrant, MediaRange

ADMIN = Principal(user_id=None, display_name="admin", platform_admin=True)
NON_ADMIN = Principal(user_id=uuid4(), display_name="user", platform_admin=False)


async def test_browser_media_access_and_proxy(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    cluster_id, node_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-bm"))
            session.add(Project(id=project_id, name="p-bm"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-bm",
                    endpoint="https://127.0.0.1:8443",
                    certificate_sha256=b"m" * 32,
                    capabilities=[CAPABILITY_BROWSER_ISO, CAPABILITY_BROWSER_ISO_BOOT],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-bm",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )

        access = MediaAccess(
            db, FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60)), clock, 120
        )
        with pytest.raises(ConsoleRefusedError):
            await access.authorize(MediaRequest(VmRef(project_id, vm_id), 1, 4096), NON_ADMIN)

        # Fake Admission to exercise live & staged authorization and still_allowed branches cleanly
        grant_staged = MediaGrant(
            session_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=uuid4(),
            generation=1,
            size_bytes=4096,
            staged=True,
            expires_unix_ms=unix_ms(now + timedelta(seconds=60)),
        )
        target_staged = MediaTarget("https://127.0.0.1:8443", b"m" * 32, grant_staged, ADMIN.actor)
        assert await access.still_allowed(target_staged, None) is False
        assert await access.still_allowed(target_staged, NON_ADMIN) is False
        await access.audit(target_staged, "browser_media.open")

        # Expired grant returns False
        expired_target = MediaTarget(
            "https://127.0.0.1:8443",
            b"m" * 32,
            grant_staged.model_copy(update={"expires_unix_ms": unix_ms(now - timedelta(seconds=1))}),
            ADMIN.actor,
        )
        assert await access.still_allowed(expired_target, ADMIN) is False

        # _matches_start checks matching generation + task with browser_media_session_id
        task_id = uuid4()
        async with db.transaction() as session:
            session.add(
                OperationTask(
                    id=task_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    node_id=node_id,
                    generation=2,
                    kind="start",
                    next_attempt_at=now,
                    deadline=now + timedelta(minutes=5),
                    command={"browser_media_session_id": str(grant_staged.session_id)},
                    status="PENDING",
                )
            )
        async with db.transaction() as session:
            vm_row = await session.get(ManagedVm, vm_id)
            assert vm_row is not None
            vm_row.generation = 2
            assert await MediaAccess._matches_start(session, vm_row, grant_staged) is True

        # MediaProxy pump + serve + watch + error paths
        proxy = MediaProxy(
            BackendSettings(
                virtual_media_max_sessions=1,
                virtual_media_total_rate_mib=10,
                virtual_media_session_rate_mib=10,
            )
        )
        sent_to_agent: list[bytes] = []
        sent_to_browser_frames: list[bytes] = []
        sent_to_browser_status: list[str] = []

        agent_done = asyncio.Event()

        class _FakeBrowser:
            def __init__(self, frames: list[bytes | None]) -> None:
                self._frames = iter(frames)

            async def receive_frame(self) -> bytes | None:
                nxt = next(self._frames, None)
                if nxt is None:
                    await asyncio.sleep(0.05)
                return nxt

            async def send_frame(self, data: bytes) -> None:
                sent_to_browser_frames.append(data)

            async def send_status(self, data: str) -> None:
                sent_to_browser_status.append(data)

            async def close(self, code: int, reason: str = "") -> None:
                _ = (code, reason)

        class _FakeChannel:
            def __init__(self, items: list[object]) -> None:
                self._items = iter(items)

            def __aiter__(self) -> _FakeChannel:
                return self

            async def __anext__(self) -> object:
                try:
                    return next(self._items)
                except StopIteration as stop:
                    await agent_done.wait()
                    raise StopAsyncIteration from stop

            async def send(self, data: bytes) -> None:
                sent_to_agent.append(data)
                agent_done.set()

        class _FakeAgents:
            @asynccontextmanager
            async def browser_media(self, _ep: str, *, pin: bytes, grant: object):  # type: ignore[no-untyped-def]
                _ = (pin, grant)
                yield _FakeChannel([MediaRange(offset=0, length=512).to_frame(), '{"state": "mounted"}'])

        monkeypatch.setattr(bm_mod, "_RECHECK_SECONDS", 0.01)
        await proxy.serve(_FakeBrowser([b"DATA", None]), target_staged, _FakeAgents(), AsyncMock(return_value=True))  # type: ignore[arg-type]
        assert sent_to_agent == [b"DATA"]
        assert len(sent_to_browser_frames) == 1
        assert len(sent_to_browser_status) == 1

        # Invalid browser frame triggers AgentError
        with pytest.raises(AgentError, match="invalid browser ISO frame"):
            await proxy._to_agent(_FakeBrowser([b""]), _FakeChannel([]))  # type: ignore[arg-type]

        # Watch returning False stops cleanly
        await MediaProxy._watch(AsyncMock(return_value=False))

        # Invalid channel JSON/websocket exception raises AgentError
        class _BadChan(_FakeChannel):
            async def __anext__(self) -> object:
                raise WebSocketException("gone")

        with pytest.raises(AgentError, match="invalid or disconnected"):
            await MediaProxy._to_browser(_FakeBrowser([]), _BadChan([]), 4096)  # type: ignore[arg-type]

        # Exhausted session slots raise AgentError
        async with proxy._slots:
            with pytest.raises(AgentError, match="too many browser ISO"):
                await proxy.serve(_FakeBrowser([]), target_staged, _FakeAgents(), AsyncMock(return_value=True))  # type: ignore[arg-type]
    finally:
        await db.dispose()


async def test_datastore_cluster_service_lifecycle(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    cluster_id, node_id, project_id, vm1, vm2 = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool1, pool2, disk1, disk2 = uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-dc"))
            session.add(Project(id=project_id, name="p-dc"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-dc",
                    endpoint="https://127.0.0.1:8443",
                    certificate_sha256=b"d" * 32,
                )
            )
            await session.flush()
            session.add_all(
                [
                    StoragePool(
                        id=pool1,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="hot-pool",
                        type="dir",
                        state="active",
                        capacity_bytes=100 << 30,
                        allocation_bytes=92 << 30,
                        available_bytes=8 << 30,
                        first_seen_at=now,
                    ),
                    StoragePool(
                        id=pool2,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="cold-pool",
                        type="dir",
                        state="active",
                        capacity_bytes=100 << 30,
                        allocation_bytes=10 << 30,
                        available_bytes=90 << 30,
                        first_seen_at=now,
                    ),
                    ManagedVm(
                        id=vm1,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm1",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                    ManagedVm(
                        id=vm2,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm2",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    VirtualDisk(
                        id=disk1,
                        project_id=project_id,
                        vm_id=vm1,
                        pool_id=pool1,
                        volume_name="virtbyte-vm1-root.qcow2",
                        role="root",
                        slot=0,
                        capacity_bytes=20 << 30,
                        state="READY",
                    ),
                    VirtualDisk(
                        id=disk2,
                        project_id=project_id,
                        vm_id=vm2,
                        pool_id=pool1,
                        volume_name="virtbyte-vm2-root.qcow2",
                        role="root",
                        slot=0,
                        capacity_bytes=20 << 30,
                        state="READY",
                    ),
                ]
            )

        ops_stub = SimpleNamespace(
            move_disk=AsyncMock(
                return_value=TaskAccepted(vm_id=vm1, task_id=uuid4(), task_url="/t/2", status="QUEUED", replayed=False)
            )
        )
        async with db.transaction() as session:
            svc = DatastoreClusterService(session, ops_stub, lambda: now)  # type: ignore[arg-type]

            with pytest.raises(StoragePolicyNotFoundError):
                await svc.create_cluster(DatastoreClusterCreate(name="bad-pol", default_policy_id=uuid4()))

            dc = await svc.create_cluster(
                DatastoreClusterCreate(name="tier1-dc", cluster_id=cluster_id, sdrs_enabled=True, sdrs_mode="automated")
            )
            with pytest.raises(DatastoreClusterConflictError):
                await svc.create_cluster(DatastoreClusterCreate(name="tier1-dc"))

            with pytest.raises(HostPoolNotFoundError):
                await svc.upsert_member(dc.id, DatastoreMemberUpsert(pool_id=uuid4()))

            await svc.upsert_member(dc.id, DatastoreMemberUpsert(pool_id=pool1, maintenance_mode=True, weight=100))
            await svc.upsert_member(dc.id, DatastoreMemberUpsert(pool_id=pool1, maintenance_mode=True, weight=200))
            await svc.upsert_member(dc.id, DatastoreMemberUpsert(pool_id=pool2, maintenance_mode=False, weight=100))
            assert len(await svc.list_clusters()) == 1

            rule = await svc.create_affinity_rule(
                dc.id, StorageAffinityRuleCreate(name="sep-rule", rule_type="vm_anti_affinity", vm_ids=[vm1, vm2])
            )
            with pytest.raises(DatastoreClusterConflictError):
                await svc.create_affinity_rule(
                    dc.id, StorageAffinityRuleCreate(name="sep-rule", rule_type="vm_anti_affinity", vm_ids=[vm1])
                )

            eval_res = await svc.evaluate_sdrs(dc.id)
            assert eval_res.generated >= 1
            recs = await svc.list_recommendations(dc.id)
            assert len(recs) == eval_res.generated

            # Dismiss first, apply remaining or run automated ticks
            dismissed = await svc.dismiss_recommendation(dc.id, recs[0].id)
            assert dismissed.status == "DISMISSED"
            with pytest.raises(DatastoreClusterConflictError):
                await svc.dismiss_recommendation(dc.id, recs[0].id)
            with pytest.raises(DatastoreClusterConflictError):
                await svc.apply_recommendation(dc.id, recs[0].id, audit=SimpleNamespace(actor="op", request_id="r"))  # type: ignore[arg-type]

            dispatched_cb: list[int] = []
            dispatched = await svc.run_background_ticks(on_dispatched=lambda: dispatched_cb.append(1))
            assert dispatched >= 1 and dispatched_cb == [1]

            await svc.delete_affinity_rule(dc.id, rule.id)
            with pytest.raises(DatastoreClusterNotFoundError):
                await svc.delete_affinity_rule(dc.id, uuid4())

            await svc.remove_member(dc.id, pool1)
            with pytest.raises(HostPoolNotFoundError):
                await svc.remove_member(dc.id, uuid4())

            await svc.delete_cluster(dc.id)
            with pytest.raises(DatastoreClusterNotFoundError):
                await svc._require_cluster(uuid4())
    finally:
        await db.dispose()
