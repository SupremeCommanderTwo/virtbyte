"""
Unit tests closing coverage gaps in ISO uploads, IPAM, event watcher, task engine, live events, and console.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from virtbyte_backend.db import Database
from virtbyte_backend.domain.compute import LEASE, TaskStatus
from virtbyte_backend.domain.console_access import ConsoleCredentials, ConsoleWorker
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.principals import Principal, ResourceScope
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    ConsoleRefusedError,
    InvalidRequestError,
    IsoStateError,
    NodeUnavailableError,
    VirtualNetworkNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore, StoreError
from virtbyte_backend.models import (
    Cluster,
    ConsoleSession,
    IsoImage,
    ManagedVm,
    Node,
    OperationTask,
    Project,
    VirtualNetwork,
)
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.schemas.networking import VirtualNetworkCreate
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.console import ConsoleService
from virtbyte_backend.services.console.tokens import ConsoleTarget
from virtbyte_backend.services.live_events import MAX_SUBSCRIBERS, LiveEventBus, TooManyEventSubscribersError
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.networking.networks_ipam import NetworkIpamCoordinator
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.storage_ops.isos import IsoLibraryCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_backend.workers.tasks.delivery import Delivery, ExistingPool
from virtbyte_backend.workers.tasks.engine import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import (
    CAPABILITY_CONSOLE_SPICE,
    CAPABILITY_EVENTS,
    CAPABILITY_NETWORK_ADMIN,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import CommandKind, CommandRequest
from virtbyte_contracts.console import CAPABILITY_CONSOLE
from virtbyte_contracts.events import HypervisorEvent


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_isos_networks_ipam_and_live_events_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = _now()
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5))
    cluster_id, node_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool_uuid, net_id = uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="cl-iso"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="node-iso",
                    endpoint="https://10.0.0.1:8443",
                    certificate_sha256=b"a" * 32,
                    capabilities=[
                        CAPABILITY_NETWORK_ADMIN,
                        CAPABILITY_STORAGE_ADMIN,
                        CAPABILITY_CONSOLE,
                        CAPABILITY_CONSOLE_SPICE,
                    ],
                    last_seen_at=now,
                    hypervisor_received_at=now,
                )
            )
            session.add(Project(id=project_id, name="proj-iso"))
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-iso",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    generation=1,
                    adopted=True,
                )
            )

        store = ImageStore(tmp_path / "store")
        agents: Any = SimpleNamespace(
            upload_pool_volume_content=AsyncMock(return_value=SimpleNamespace(sha256="a" * 64, file_bytes=4)),
            delete_pool_volume=AsyncMock(),
            define_network=AsyncMock(
                return_value=SimpleNamespace(network_uuid=uuid4(), name="vnet1", bridge="virbr1", active=True)
            ),
            delete_network=AsyncMock(side_effect=AgentError("del-net down")),
            sync_floating_ip=AsyncMock(side_effect=AgentError("fip down")),
        )

        async def _chunks(data: bytes = b"DATA") -> AsyncIterator[bytes]:
            yield data

        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            comp = ComputeService(session, adm, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(policy, require_kvm=False), clock)
            mgmt = ManagementService(session, adm, comp, prov, clock)
            coord = IsoLibraryCoordinator(session, adm, mgmt, StorageSupport(NodeRepository(session), agents, store))

            iso_ready = IsoImage(
                project_id=project_id,
                name="ready.iso",
                sha256="a" * 64,
                size_bytes=4,
                state="READY",
                node_id=node_id,
                pool_uuid=pool_uuid,
                volume_name="ready.iso",
            )
            iso_pool = IsoImage(
                project_id=project_id,
                name="pool.iso",
                sha256="30" * 32,
                size_bytes=4,
                state="UPLOADING",
                node_id=node_id,
                pool_uuid=pool_uuid,
                volume_name="pool.iso",
            )
            iso_store = IsoImage(
                project_id=project_id,
                name="store.iso",
                sha256="f" * 64,
                size_bytes=4,
                state="UPLOADING",
            )
            iso_bad_loc = IsoImage(
                project_id=project_id,
                name="badloc.iso",
                sha256="c" * 64,
                size_bytes=4,
                state="UPLOADING",
                pool_uuid=pool_uuid,
                volume_name=None,
            )
            session.add_all([iso_ready, iso_pool, iso_store, iso_bad_loc])
            await session.flush()

            with pytest.raises(IsoStateError):
                await coord.upload_iso(project_id, iso_ready.id, _chunks(), 4)
            with pytest.raises(InvalidRequestError, match="Content-Length"):
                await coord.upload_iso(project_id, iso_pool.id, _chunks(), 99)

            iso_pool.state = "UPLOADING"
            view = await coord.upload_iso(project_id, iso_pool.id, _chunks(), 4)
            assert view.state == "READY"

            # Upload pool failure + HTTPException branch
            iso_pool.state = "UPLOADING"
            agents.upload_pool_volume_content = AsyncMock(side_effect=AgentError("agent fail"))
            with pytest.raises(InvalidRequestError, match="agent fail"):
                await coord.upload_iso(project_id, iso_pool.id, _chunks(), 4)
            assert iso_pool.state == "FAILED"

            iso_pool.state = "UPLOADING"
            agents.upload_pool_volume_content = AsyncMock(side_effect=HTTPException(499, "client gone"))
            with pytest.raises(HTTPException):
                await coord.upload_iso(project_id, iso_pool.id, _chunks(), 4)
            assert iso_pool.state == "FAILED"

            # Missing node_id / volume_name on pool iso
            with pytest.raises(InvalidRequestError, match="missing libvirt pool location"):
                await coord._upload_iso_to_pool(iso_bad_loc, _chunks())
            iso_bad_loc.node_id = node_id
            with pytest.raises(InvalidRequestError, match="missing libvirt pool location"):
                await coord._upload_iso_to_pool(iso_bad_loc, _chunks())

            # _delete_pool_iso_volume with missing node_id
            iso_no_node = IsoImage(
                project_id=project_id,
                name="nn.iso",
                sha256="d" * 64,
                size_bytes=4,
                state="READY",
                pool_uuid=pool_uuid,
                volume_name="nn.iso",
            )
            await coord._delete_pool_iso_volume(iso_no_node, strict=False)
            with pytest.raises(InvalidRequestError, match="missing node_id"):
                await coord._delete_pool_iso_volume(iso_no_node, strict=True)

            # Store upload: StoreError + hash mismatch
            store.receive = AsyncMock(side_effect=StoreError("disk full"))  # type: ignore[method-assign]
            with pytest.raises(InvalidRequestError, match="disk full"):
                await coord.upload_iso(project_id, iso_store.id, _chunks(), 4)
            iso_store.state = "UPLOADING"
            store.receive = AsyncMock(return_value=SimpleNamespace(size=4, sha256="0" * 64))  # type: ignore[method-assign]
            with pytest.raises(InvalidRequestError, match="does not match"):
                await coord.upload_iso(project_id, iso_store.id, _chunks(), 4)

            # NetworkIpamCoordinator gaps
            ipam = NetworkIpamCoordinator(session, adm, agents)
            with pytest.raises(InvalidRequestError):
                await ipam.create_network(VirtualNetworkCreate(node_id=node_id, name="badcidr", cidr="not-a-cidr"))
            agents.define_network = AsyncMock(side_effect=AgentError("define fail"))
            with pytest.raises(NodeUnavailableError, match="define fail"):
                await ipam.create_network(VirtualNetworkCreate(node_id=node_id, name="netboom", bridge_name="virbr99"))
            with pytest.raises(VirtualNetworkNotFoundError):
                await ipam.delete_network(uuid4())

            vnet = VirtualNetwork(
                id=net_id,
                cluster_id=cluster_id,
                node_id=node_id,
                libvirt_uuid=uuid4(),
                name="net1",
                forward_mode="nat",
                state="ACTIVE",
            )
            session.add(vnet)
            await session.flush()
            with pytest.raises(NodeUnavailableError, match="del-net down"):
                await ipam.delete_network(net_id)

            alloc: Any = SimpleNamespace(id=uuid4(), ip_address="192.0.2.10", mac=None)
            await ipam._sync_floating(project_id, uuid4(), alloc, action="bind")
            with pytest.raises(NodeUnavailableError, match="fip down"):
                await ipam._sync_floating(project_id, vm_id, alloc, action="bind")

        # LiveEventBus full queue eviction, max subscribers, close, and filtering
        bus = LiveEventBus()
        p_id = uuid4()
        async with bus.subscribe(project_id=p_id, admin=False, replay=0) as tail:
            # Overflow queue (MAX_SUBSCRIBER_QUEUE) to exercise full queue drop
            for i in range(600):
                bus.publish(
                    LiveEventNotice(
                        seq=0,
                        occurred_at_unix_ms=i,
                        source="libvirt",
                        kind="lifecycle",
                        node_id=node_id,
                        cluster_id=cluster_id,
                        project_id=p_id,
                    )
                )
            first = await anext(tail)
            assert first.seq >= 1

        # Fill MAX_SUBSCRIBERS and confirm TooManyEventSubscribersError
        contexts: list[Any] = []
        try:
            for _ in range(MAX_SUBSCRIBERS):
                cm = bus.subscribe(project_id=None, admin=True, replay=0)
                await cm.__aenter__()
                contexts.append(cm)
            with pytest.raises(TooManyEventSubscribersError):
                async with bus.subscribe(project_id=None, admin=True, replay=0):
                    pass
            bus.close()
        finally:
            for cm in contexts:
                await cm.__aexit__(None, None, None)

        # Notice with no project for non-admin subscriber is ignored
        assert bus.recent(project_id=None, admin=False) == []
    finally:
        await db.dispose()


async def test_event_watcher_task_engine_and_console_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = _now()
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5))
    cluster_id, node_id, project_id, vm_id, lv_uuid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="cl-eng"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="node-eng",
                    endpoint="https://10.0.0.2:8443",
                    certificate_sha256=b"b" * 32,
                    capabilities=[
                        CAPABILITY_EVENTS,
                        CAPABILITY_CONSOLE,
                        CAPABILITY_CONSOLE_SPICE,
                        CAPABILITY_VM_ACTIONS,
                    ],
                    last_seen_at=now,
                    hypervisor_received_at=now,
                )
            )
            session.add(Project(id=project_id, name="proj-eng"))
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=lv_uuid,
                    name="vm-eng",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    generation=2,
                    adopted=True,
                )
            )

        # EventWatcher gaps: reconcile_streams + DomainRefresher fallback + poll_node
        @asynccontextmanager
        async def _stream(_ep: str, *, pin: bytes, after_seq: int = 0) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
            _ = (pin, after_seq)

            async def _gen() -> AsyncIterator[HypervisorEvent]:
                yield HypervisorEvent(
                    seq=1,
                    occurred_at_unix_ms=100,
                    source="libvirt",
                    kind="lifecycle",
                    domain_uuid=lv_uuid,
                    domain_name="vm-eng",
                )
                await asyncio.sleep(0.02)

            yield _gen()

        refresher = SimpleNamespace(poll_node=AsyncMock(return_value=True), poll_domain=AsyncMock(return_value=False))
        watcher = HypervisorEventWatcher(
            db,
            SimpleNamespace(stream_events=_stream),
            LiveEventBus(),
            EventWatcherOptions(refresher=refresher, sync_interval=0.05, refresh_debounce_seconds=0.01),
        )
        await watcher.reconcile_streams()
        await asyncio.sleep(0.04)
        await watcher.stop()

        n1 = LiveEventNotice(
            seq=1,
            occurred_at_unix_ms=1,
            source="libvirt",
            kind="lifecycle",
            node_id=node_id,
            cluster_id=cluster_id,
            project_id=project_id,
            vm_id=vm_id,
            domain_uuid=lv_uuid,
        )
        await watcher._refresh_batch(node_id, [n1])
        refresher.poll_domain.assert_awaited()
        refresher.poll_node.assert_awaited()

        # TaskEngine gaps: _holds_leadership, _deliver_slot failure, _deliver AgentError, _renew
        cmd_req = CommandRequest(
            command_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            generation=1,
            libvirt_uuid=lv_uuid,
            kind=CommandKind.START,
            deadline_unix_ms=9999999999999,
        )
        task_row = OperationTask(
            id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            command_id=cmd_req.command_id,
            kind=CommandKind.START.value,
            generation=1,
            command=cmd_req.model_dump(mode="json"),
            status=TaskStatus.RUNNING.value,
            attempts=1,
            deadline=now + timedelta(minutes=10),
            next_attempt_at=now,
            worker_id="other-worker",
            claim_epoch=1,
            lease_until=now + LEASE,
            created_at=now,
            updated_at=now,
        )
        async with db.transaction() as session:
            session.add(task_row)

        sender: Any = SimpleNamespace(
            send_command=AsyncMock(side_effect=AgentError("agent down")),
            command_status=AsyncMock(),
        )
        engine = TaskEngine(
            db,
            sender,
            TaskEngineOptions(clock=clock, interval=1.0, concurrency=2, backend_id=uuid4()),
            store=ImageStore(tmp_path / "eng_store"),
        )
        assert await engine._holds_leadership() is True
        delivery = Delivery(
            task_id=task_row.id,
            claim_epoch=1,
            request=cmd_req,
            endpoint="https://10.0.0.2:8443",
            pin=b"b" * 32,
            cluster_id=cluster_id,
            image=ExistingPool(resolved_pool_uuid=uuid4()),
        )
        assert await engine._renew(delivery) is False  # wrong worker_id

        engine._node_active[node_id] += 1
        engine._execution.complete = AsyncMock(side_effect=RuntimeError("db fail"))  # type: ignore[method-assign]
        await engine._deliver_slot(delivery)
        assert node_id not in engine._node_active

        # ConsoleService gaps
        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            adm.guest_state = AsyncMock(return_value="running")  # type: ignore[method-assign]
            cs = ConsoleService(
                session,
                adm,
                ConsoleWorker(backend_id=uuid4(), clock=clock, secret="top-secret"),
                agents=SimpleNamespace(vm_screenshot=AsyncMock(side_effect=AgentError("scr fail"))),
            )
            cs._vms.guest_state = AsyncMock(return_value="running")  # type: ignore[method-assign]
            with pytest.raises(VmNotFoundError):
                await cs.grant(VmRef(project_id, uuid4()), actor="op", browser="b1")
            with pytest.raises(ConsoleRefusedError, match="scr fail"):
                await cs.screenshot(project_id, vm_id)
            cs._agents = None
            with pytest.raises(ConsoleRefusedError, match="no agent client"):
                await cs.screenshot(project_id, vm_id)

            # Attach cross-process verification fail & target refusal checks
            other_sess = ConsoleSession(
                id=uuid4(),
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                actor="op",
                protocol="serial",
                browser_hash=b"1" * 32,
                ticket_hash=b"2" * 32,
                backend_id=uuid4(),
                generation=2,
                state="ACTIVE",
                created_at=now,
                connect_before=now + timedelta(seconds=30),
                expires_at=now - timedelta(seconds=1),
                grant_mac=b"0" * 32,
            )
            session.add(other_sess)
            await session.flush()

            admin_uid = uuid4()
            admin_p = Principal(
                user_id=admin_uid,
                display_name="op",
                platform_admin=False,
                permissions={project_id: frozenset({"member.manage", "vm.console"})},
                scopes={project_id: ResourceScope.ALL},
            )
            other_sess.actor = admin_p.actor
            # Not _can_access (actor mismatch)
            assert "no longer have access" in str(
                await cs.target(other_sess, Principal(user_id=uuid4(), display_name="other", platform_admin=False))
            )
            # _can_access forbidden
            denied_p = Principal(user_id=admin_uid, display_name="op", platform_admin=False)
            assert not await cs._can_access(other_sess, denied_p)
            # Expired check
            assert "expired" in str(await cs.target(other_sess, admin_p))
            # missing serial capability -> no longer relay; then restore capability -> endpoint changed
            other_sess.expires_at = now + timedelta(minutes=5)
            other_target = ConsoleTarget("https://other:8443", b"b" * 32, node_id, lv_uuid, 2, protocol="serial")
            assert "no longer relay" in str(await cs.target(other_sess, admin_p, connected=other_target))
            other_sess.protocol = "spice"
            assert "endpoint changed" in str(
                await cs.target(
                    other_sess,
                    admin_p,
                    connected=ConsoleTarget("https://other:8443", b"b" * 32, node_id, lv_uuid, 2, protocol="spice"),
                )
            )
            # attach failure
            assert await cs.attach(project_id, uuid4(), ConsoleCredentials("op", "t", "b")) is None
    finally:
        await db.dispose()
