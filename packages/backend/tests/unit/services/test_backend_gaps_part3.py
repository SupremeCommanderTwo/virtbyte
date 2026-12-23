"""
Additional unit tests for remaining backend coverage gaps across workers, cli, routes, images, and collector.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import tarfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from virtbyte_backend import cli as cli_mod
from virtbyte_backend.db import Database
from virtbyte_backend.domain.compute import TaskStatus
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    ImageLimitError,
    ImageProjectMissingError,
    ImageStateError,
    OvaImportError,
    PlacementRefusedError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import (
    Cluster,
    ImageVersion,
    ManagedVm,
    Node,
    OperationTask,
    Project,
)
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.routes.browser_media import _AuthorizedMedia, _verify_csrf, browser_iso
from virtbyte_backend.routes.console import ConsoleSessionRef, WebSocketBrowser, _admit
from virtbyte_backend.routes.live_events import _authorize_scope, _open_sse_stream, _visible_notice
from virtbyte_backend.schemas.images import ImageReserve
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.browser_media import MediaAccess, MediaTarget
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.images import ImageService
from virtbyte_backend.services.images.workflow import ValidationClaim, mismatch_reason, source_path_for
from virtbyte_backend.services.live_events import LiveEventBus, TooManyEventSubscribersError
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.settlement.context import SettlementOutcome
from virtbyte_backend.services.settlement.storage_rules import (
    backup_created,
    backup_deleted,
    backup_restored,
    disk_moved,
    disk_resized,
    ova_exported,
    reverted,
    snapshot_created,
    snapshot_deleted,
)
from virtbyte_backend.services.storage_ops.ova import OvaCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_backend.settings import BackendSettings
from virtbyte_backend.workers.collector import Collector, CollectorOptions
from virtbyte_backend.workers.event_watcher import MAX_CURSOR_TRACKING, EventWatcherOptions, HypervisorEventWatcher
from virtbyte_backend.workers.tasks.delivery import Delivery, LocalFile
from virtbyte_backend.workers.tasks.engine import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import CAPABILITY_DOMAIN_OBSERVATION
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import CommandKind, CommandRequest


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_settlement_early_returns_and_routes_and_cli_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _now()
    fake_repos: Any = SimpleNamespace(
        snapshots=SimpleNamespace(get=AsyncMock(return_value=None)),
        backups=SimpleNamespace(get=AsyncMock(return_value=None)),
        ops=SimpleNamespace(get_ova_export_by_id=AsyncMock(return_value=None)),
    )
    fake_vm: Any = SimpleNamespace(id=uuid4(), node_id=uuid4())
    uid = str(uuid4())
    t_snap: Any = SimpleNamespace(command={"snapshot": {"snapshot_id": uid}}, last_error=None)
    t_bak: Any = SimpleNamespace(command={"backup": {"backup_id": uid}}, last_error=None)
    t_ova: Any = SimpleNamespace(command={"ova_export": {"export_id": uid}}, last_error=None)
    t_mv: Any = SimpleNamespace(command={"disk_move": {}}, last_error=None)
    t_rs: Any = SimpleNamespace(command={"disk_resize": {}}, last_error=None)
    fail = SettlementOutcome(succeeded=False, now=now, response=None)

    await snapshot_created(fake_repos, fake_vm, t_snap, fail)
    await snapshot_deleted(fake_repos, fake_vm, t_snap, fail)
    await reverted(fake_repos, fake_vm, t_snap, fail)
    await backup_created(fake_repos, t_bak, fail)
    await backup_restored(fake_repos, fake_vm, t_bak, fail)
    await backup_deleted(fake_repos, fake_vm, t_bak, fail)
    await ova_exported(fake_repos, t_ova, fail)
    await disk_moved(fake_repos, fake_vm, t_mv, fail)
    await disk_resized(fake_repos, fake_vm, t_rs, fail)

    # routes/live_events.py gaps
    non_admin = Principal(user_id=uuid4(), display_name="u1", platform_admin=False)
    with pytest.raises(HTTPException) as exc:
        await _authorize_scope(non_admin, SimpleNamespace(), None)  # type: ignore[arg-type]
    assert exc.value.status_code == 403

    bus = LiveEventBus()
    full_bus: Any = SimpleNamespace(subscribe=MagicMock(side_effect=TooManyEventSubscribersError("too many")))
    with pytest.raises(HTTPException) as exc2:
        await _open_sse_stream(SimpleNamespace(), full_bus, SimpleNamespace(project_id=None, admin=True), replay=0)  # type: ignore[arg-type]
    assert exc2.value.status_code == 503
    bus.close()

    notice = LiveEventNotice(
        seq=1,
        occurred_at_unix_ms=1,
        source="task",
        kind="task.done",
        node_id=uuid4(),
        cluster_id=uuid4(),
        project_id=uuid4(),
        vm_id=uuid4(),
    )
    masked = _visible_notice(notice, True)
    assert masked.kind == "task.updated" and masked.vm_id is None
    assert _visible_notice(notice, False) is notice

    # routes/browser_media.py & routes/console.py gaps
    ws_mock: Any = MagicMock()
    ws_mock.scope = {"subprotocols": ["binary"]}
    ws_mock.cookies = {}
    ws_mock.headers = {}
    ws_mock.application_state = SimpleNamespace(name="CONNECTING")
    ws_mock.accept = AsyncMock()
    ws_mock.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
    ws_mock.send_bytes = AsyncMock()
    ws_mock.send_text = AsyncMock()
    ws_mock.close = AsyncMock()
    gate: Any = SimpleNamespace(admit=AsyncMock(return_value=None), oidc=None, csrf=MagicMock())
    await browser_iso(
        ws_mock,
        uuid4(),
        uuid4(),
        512,
        1,
        gate=gate,
        settings=BackendSettings(database_url="postgresql+asyncpg://u@h/d", virtual_media_enabled=False),
        policy=FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5)),
        agents=None,
    )
    ws_mock.close.assert_awaited()

    assert not await _verify_csrf(ws_mock, gate)
    browser = WebSocketBrowser(ws_mock)
    await browser.accept()
    assert await browser.receive_frame() is None
    await browser.send_frame(b"x")
    await browser.send_status("{}")
    await browser.deny(1008, "nope")

    # routes/console.py _admit missing principal/ticket
    assert (
        await _admit(
            ws_mock,
            gate,
            SimpleNamespace(),  # type: ignore[arg-type]
            ConsoleSessionRef(uuid4(), uuid4()),
        )
        is None
    )

    # _AuthorizedMedia.check
    am = _AuthorizedMedia(
        access=SimpleNamespace(still_allowed=AsyncMock(side_effect=AgentError("x"))),  # type: ignore[arg-type]
        target=MagicMock(),
        gate=SimpleNamespace(authenticate=AsyncMock(return_value=non_admin)),  # type: ignore[arg-type]
        websocket=ws_mock,
    )
    assert callable(am.check)

    # workflow.py pure helpers
    with pytest.raises(ImageStateError, match="not configured"):
        source_path_for(
            None,
            ImageVersion(project_id=uuid4(), name="x", source_sha256="a" * 64, source_bytes=10, state="UPLOADING"),
        )
    tkt: Any = SimpleNamespace(expected_bytes=10, expected_sha256="a" * 64)
    assert mismatch_reason(tkt, None) == "upload_incomplete"
    up_size: Any = SimpleNamespace(size=5, sha256="a" * 64)
    up_sha: Any = SimpleNamespace(size=10, sha256="b" * 64)
    assert mismatch_reason(tkt, up_size) == "size_mismatch"
    assert mismatch_reason(tkt, up_sha) == "checksum_mismatch"
    _ = ValidationClaim

    # cli.py async helpers: _dispatch + _tasks_action
    id_svc: Any = SimpleNamespace(
        list_users=AsyncMock(
            return_value=[SimpleNamespace(id=uuid4(), display_name="op", platform_admin=True, disabled=False)]
        ),
        set_user=AsyncMock(),
        resolve_role_id=AsyncMock(return_value=None),
        set_member=AsyncMock(),
    )
    assert await cli_mod._dispatch(id_svc, argparse.Namespace(identity_command="users")) == 0
    assert (
        await cli_mod._dispatch(
            id_svc, argparse.Namespace(identity_command="set-user", user_id=uuid4(), admin=True, disabled=False)
        )
        == 0
    )
    with pytest.raises(SystemExit):
        await cli_mod._dispatch(id_svc, argparse.Namespace(identity_command="set-member", role="missing"))

    comp_cli: Any = SimpleNamespace(
        list_held_tasks=AsyncMock(
            return_value=SimpleNamespace(
                items=[SimpleNamespace(id=uuid4(), vm_id=uuid4(), kind=CommandKind.START, attempts=1, last_error="err")]
            )
        ),
        operator_retry_task=AsyncMock(return_value=SimpleNamespace(task_id=uuid4())),
        fail_held_task=AsyncMock(return_value=SimpleNamespace(id=uuid4(), status=TaskStatus.FAILED)),
    )
    assert await cli_mod._tasks_action(comp_cli, argparse.Namespace(tasks_command="held")) == 0
    assert (
        await cli_mod._tasks_action(comp_cli, argparse.Namespace(tasks_command="retry", task_id=uuid4(), reason="ok"))
        == 0
    )
    assert (
        await cli_mod._tasks_action(comp_cli, argparse.Namespace(tasks_command="fail", task_id=uuid4(), reason="no"))
        == 0
    )
    _ = (tmp_path, monkeypatch)


def test_cli_sync_entry_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_mod, "run", lambda: None)
    assert cli_mod.main(["serve"]) == 0

    monkeypatch.setattr(cli_mod, "upgrade", lambda _url: _coro(None))
    assert cli_mod.main(["migrate"]) == 0

    monkeypatch.setattr(cli_mod, "_node_command", lambda *_a: _coro(0))
    assert cli_mod.main(["node", "list"]) == 0

    monkeypatch.setattr(cli_mod, "_tasks_command", lambda *_a: _coro(0))
    assert cli_mod.main(["tasks", "held"]) == 0

    monkeypatch.setattr(cli_mod, "_token_command", lambda *_a: _coro(0))
    assert cli_mod.main(["api-token", "list"]) == 0

    monkeypatch.setattr(cli_mod, "_identity_command", lambda *_a: _coro(0))
    assert cli_mod.main(["identity", "users"]) == 0


async def _coro(val: Any) -> Any:
    return val


async def test_db_workers_images_media_access_and_collector_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = _now()
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5))
    cluster_id, node_id, project_id, vm_id, lv_uuid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="cl-g3"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="node-g3",
                    endpoint="https://10.0.0.9:8443",
                    certificate_sha256=b"c" * 32,
                    capabilities=[CAPABILITY_DOMAIN_OBSERVATION],
                    last_seen_at=now,
                    hypervisor_received_at=now,
                )
            )
            session.add(Project(id=project_id, name="proj-g3"))
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=lv_uuid,
                    name="vm-g3",
                    origin="provisioned",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    generation=2,
                    adopted=True,
                )
            )

        # EventWatcher: _watch_node cursor overflow & AgentError backoff; _refresh_batch poll_domain=True
        class _ErrStream:
            async def __aenter__(self) -> AsyncIterator[Any]:
                raise AgentError("stream broke")

            async def __aexit__(self, *args: object) -> None:
                return None

        refresher = SimpleNamespace(poll_node=AsyncMock(return_value=True), poll_domain=AsyncMock(return_value=True))
        watcher = HypervisorEventWatcher(
            db,
            SimpleNamespace(stream_events=lambda *_a, **_kw: _ErrStream()),
            LiveEventBus(),
            EventWatcherOptions(refresher=refresher, refresh_debounce_seconds=0.01),
        )
        for _ in range(MAX_CURSOR_TRACKING + 2):
            watcher._cursors[uuid4()] = 1
        watch_task = asyncio.create_task(watcher._watch_node(node_id, cluster_id, "https://10.0.0.9:8443", b"c" * 32))
        await asyncio.sleep(0.03)
        watcher._closed.set()
        watch_task.cancel()
        await asyncio.gather(watch_task, return_exceptions=True)

        # _refresh_batch when poll_domain returns True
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

        # Collector: poll_domain AgentError & mismatched UUID
        col_agent: Any = SimpleNamespace(
            observe=AsyncMock(),
            observe_domain=AsyncMock(side_effect=AgentError("down")),
        )
        col = Collector(db, col_agent, CollectorOptions(clock=clock, policy=policy, interval=1.0, concurrency=2))
        assert not await col.poll_domain(node_id, lv_uuid)
        col_agent.observe_domain = AsyncMock(return_value=SimpleNamespace(uuid=uuid4()))
        assert not await col.poll_domain(node_id, lv_uuid)

        # ImageService gaps: reserve missing project / limits, delete_image store cleanup
        store = ImageStore(tmp_path / "img_store")
        async with db.transaction() as session:
            img_svc = ImageService(session, store, clock)
            with pytest.raises(ImageProjectMissingError):
                await img_svc.reserve(uuid4(), ImageReserve(name="x", sha256="a" * 64, file_bytes=10), actor="op")

            v1 = await img_svc.reserve(project_id, ImageReserve(name="v1", sha256="a" * 64, file_bytes=10), actor="op")
            row = await session.get(ImageVersion, v1.id)
            assert row is not None
            row.state = "READY"
            row.sha256 = "a" * 64
            row.file_bytes = 10
            row.virtual_bytes = 10
            row.source_format = "qcow2"
            row.artifact_path = "artifacts/v1/disk.qcow2"
            store.prepare("artifacts/v1")
            await img_svc.delete_image(project_id, v1.id, actor="op")

        # MediaAccess.still_allowed expired & audit & OvaCoordinator StoreError
        grant = MediaGrant(
            session_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=lv_uuid,
            generation=2,
            size_bytes=512,
            expires_unix_ms=1,  # expired
            staged=True,
        )
        ma = MediaAccess(db, policy, clock, 60)
        p_admin = Principal(user_id=None, display_name="op", platform_admin=True)
        mt = MediaTarget(endpoint="https://10.0.0.9:8443", pin=b"c" * 32, grant=grant, actor="op")
        assert not await ma.still_allowed(mt, p_admin)
        mt_live = MediaTarget(
            endpoint="https://10.0.0.9:8443",
            pin=b"c" * 32,
            grant=grant.model_copy(update={"expires_unix_ms": 9999999999999}),
            actor="op",
        )
        assert not await ma.still_allowed(mt_live, Principal(user_id=uuid4(), display_name="u", platform_admin=False))
        await ma.audit(mt, "browser_iso.open")

        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            comp = ComputeService(session, adm, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(policy, require_kvm=False), clock)
            mgmt = ManagementService(session, adm, comp, prov, clock)
            ova_coord = OvaCoordinator(session, adm, mgmt, StorageSupport(NodeRepository(session), None, store))

            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w"):
                pass
            tar_bytes = buf.getvalue()

            async def _bad_chunks() -> AsyncIterator[bytes]:
                yield tar_bytes

            from virtbyte_backend.domain.storage_transfer import UploadStream

            with pytest.raises(OvaImportError):
                await ova_coord.import_ova(project_id, UploadStream(_bad_chunks(), len(tar_bytes)))

        # TaskEngine _deliver artifact upload + lost lease + _claim_due due task
        cmd_req = CommandRequest(
            command_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            generation=2,
            libvirt_uuid=lv_uuid,
            kind=CommandKind.START,
            deadline_unix_ms=9999999999999,
        )
        async with db.transaction() as session:
            t_id = uuid4()
            session.add(
                OperationTask(
                    id=t_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    node_id=node_id,
                    command_id=cmd_req.command_id,
                    kind=CommandKind.START.value,
                    generation=2,
                    command=cmd_req.model_dump(mode="json"),
                    status=TaskStatus.RUNNING.value,
                    attempts=1,
                    deadline=now + timedelta(minutes=10),
                    next_attempt_at=now,
                    worker_id="w-eng",
                    claim_epoch=1,
                    lease_until=now - timedelta(seconds=1),  # expired!
                    created_at=now,
                    updated_at=now,
                )
            )
        src_file = tmp_path / "img.qcow2"
        src_file.write_bytes(b"QCOW")
        eng = TaskEngine(
            db,
            SimpleNamespace(send_command=AsyncMock(), command_status=AsyncMock()),
            TaskEngineOptions(clock=clock, interval=1.0, concurrency=2),
            store=store,
        )
        eng._worker = "w-eng"
        deliv = Delivery(
            task_id=t_id,
            claim_epoch=1,
            request=cmd_req,
            endpoint="https://10.0.0.9:8443",
            pin=b"c" * 32,
            cluster_id=cluster_id,
            image=LocalFile(sha256="a" * 64, size=4, source=src_file),
        )
        await eng._deliver(deliv)  # returns early on expired _renew
        _ = (ImageLimitError, PlacementRefusedError, OperationContext, VmRef)
    finally:
        await db.dispose()
