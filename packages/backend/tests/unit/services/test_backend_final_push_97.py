"""
Targeted unit tests closing final coverage gaps across routes, domain rules, and core backend services.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies.auth import SESSION_COOKIE
from virtbyte_backend.domain.backups import InvalidCronError, next_cron_run, select_prunable_backups
from virtbyte_backend.domain.console_access import ConsoleWorker
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.domain.vds import validate_portgroup_input
from virtbyte_backend.errors import (
    ImageRejectedError,
    InvalidRequestError,
    NodeUnavailableError,
    PlacementRefusedError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.integrations.image_tool import ToolError, ToolFailedError, ToolTimeoutError
from virtbyte_backend.models import (
    Cluster,
    ImageVersion,
    ManagedVm,
    Node,
    OvaExport,
    Project,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.routes import libraries as lib_routes
from virtbyte_backend.routes import online_ops as oo_routes
from virtbyte_backend.routes import tags as tag_routes
from virtbyte_backend.routes.browser_media import _AuthorizedMedia, _relay, _verify_csrf
from virtbyte_backend.routes.console import WebSocketBrowser
from virtbyte_backend.routes.live_events import _authorize_scope, _open_sse_stream
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.schemas.online_ops import HotPlugDiskAttachRequest, HotPlugDiskDetachRequest
from virtbyte_backend.schemas.resilience import FaultToleranceEnableRequest, LiveMigrateRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.browser_media import MediaAccess, MediaTarget
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.console_relay import ConsoleRelay
from virtbyte_backend.services.image_validation import _format_data, _virtual_size, normalize
from virtbyte_backend.services.images.pool_media import PoolMediaCoordinator
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.online_ops.hot_plug import HotPlugCoordinator
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.resilience.fault_tolerance import FaultToleranceCoordinator
from virtbyte_backend.services.resilience.migration import LiveMigrationCoordinator
from virtbyte_backend.services.storage_ops.ova import OvaCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.agent import (
    CAPABILITY_FAULT_TOLERANCE,
    CAPABILITY_LIVE_MIGRATION,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_RETAINED_DISKS,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import MAX_DATA_DISKS, CloudInitSpec, HardwareProfile


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_routes_domain_and_validation_gaps(tmp_path: Path) -> None:
    now = _now()
    p_id = uuid4()
    principal = Principal(user_id=None, display_name="op", platform_admin=True)

    # routes/libraries.py + routes/tags.py + routes/online_ops.py direct calls
    ssh_pub = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    synced_result: Any = SimpleNamespace(status="synced")
    lib_svc: Any = SimpleNamespace(
        list_libraries=AsyncMock(return_value=[]),
        delete_library=AsyncMock(),
        list_items=AsyncMock(return_value=[]),
        delete_item=AsyncMock(),
        sync_library=AsyncMock(return_value=synced_result),
        create_spec=AsyncMock(return_value="spec"),
        update_spec=AsyncMock(return_value="spec2"),
        delete_spec=AsyncMock(),
        render_for_vm=AsyncMock(
            return_value=CloudInitSpec(hostname="web-01", username="ubuntu", ssh_authorized_keys=[ssh_pub])
        ),
    )
    assert await lib_routes.list_content_libraries(p_id, lib_svc) == []
    await lib_routes.delete_content_library(p_id, uuid4(), principal, lib_svc)
    await lib_routes.delete_content_library_item(p_id, uuid4(), uuid4(), lib_svc)
    assert await lib_routes.sync_content_library(p_id, uuid4(), principal, lib_svc, None) is synced_result
    await lib_routes.delete_customization_spec(p_id, uuid4(), principal, lib_svc)
    prev = await lib_routes.preview_customization_spec(p_id, uuid4(), lib_svc, None)
    assert prev.vm_name == "web-01"

    tag_svc: Any = SimpleNamespace(
        list_categories=AsyncMock(return_value=[]),
        delete_category=AsyncMock(),
        delete_tag=AsyncMock(),
        list_assignments=AsyncMock(return_value=[]),
        unassign_tag=AsyncMock(),
    )
    assert await tag_routes.list_tag_categories(p_id, tag_svc) == []
    await tag_routes.delete_tag_category(p_id, uuid4(), principal, tag_svc)
    await tag_routes.delete_tag(p_id, uuid4(), principal, tag_svc)
    assert await tag_routes.list_tag_assignments(p_id, tag_svc) == []
    await tag_routes.unassign_tag(p_id, uuid4(), principal, tag_svc)

    accepted = SimpleNamespace(task_id=uuid4())
    woke: list[object] = []
    oo_svc: Any = SimpleNamespace(
        detach_disk=AsyncMock(return_value=accepted),
        detach_nic=AsyncMock(return_value=accepted),
    )
    detach_disk_req = HotPlugDiskDetachRequest(disk_id=uuid4(), expected_generation=1)
    detach_nic_req: Any = SimpleNamespace(slot=1, expected_generation=1)
    await oo_routes.detach_disk(p_id, uuid4(), detach_disk_req, principal, oo_svc, "r1", "k1", woke.append)
    await oo_routes.detach_nic(p_id, uuid4(), detach_nic_req, principal, oo_svc, "r2", "k2", woke.append)
    assert len(woke) == 2

    # routes/live_events.py _authorize_scope + _open_sse_stream body
    projects_ok: Any = SimpleNamespace(require_permission=AsyncMock())
    await _authorize_scope(principal, projects_ok, p_id)
    bus = LiveEventBus()
    req_disc = SimpleNamespace(is_disconnected=AsyncMock(side_effect=[False, True]))
    notice = LiveEventNotice(
        seq=0,
        occurred_at_unix_ms=1,
        source="libvirt",
        kind="lifecycle",
        node_id=uuid4(),
        cluster_id=uuid4(),
        project_id=p_id,
    )
    bus.publish(notice)
    resp = await _open_sse_stream(req_disc, bus, SimpleNamespace(project_id=p_id, admin=True, own=False), replay=1)  # type: ignore[arg-type]
    chunks = [ch.encode() if isinstance(ch, str) else bytes(ch) async for ch in resp.body_iterator]
    assert any(b"hypervisor_event" in c for c in chunks)
    bus.close()

    # routes/browser_media.py: _verify_csrf valid, _relay, _AuthorizedMedia.check VirtbyteError -> False
    ws_valid: Any = MagicMock()
    ws_valid.headers = {"origin": "https://app"}
    ws_valid.cookies = {}
    ws_valid.receive_text = AsyncMock(return_value="tok")
    gate_ok: Any = SimpleNamespace(
        oidc=SimpleNamespace(cookie_name="vb_oidc"),
        csrf=SimpleNamespace(verify=MagicMock()),
        authenticate=AsyncMock(return_value=principal),
    )
    ws_valid.cookies = {SESSION_COOKIE: "bind-1"}
    assert await _verify_csrf(ws_valid, gate_ok)

    proxy_mock: Any = SimpleNamespace(serve=AsyncMock())
    media_target: Any = SimpleNamespace()
    am = _AuthorizedMedia(
        access=SimpleNamespace(still_allowed=AsyncMock(side_effect=VirtbyteError("denied")), audit=AsyncMock()),  # type: ignore[arg-type]
        target=media_target,
        gate=gate_ok,
        websocket=ws_valid,
    )
    await _relay(SimpleNamespace(), proxy_mock, SimpleNamespace(), am)  # type: ignore[arg-type]
    assert await am.check() is False

    # ConsoleRelay gaps: locked serve, still_allowed None, _connect no agents & AgentError
    cr = ConsoleRelay(
        SimpleNamespace(),  # type: ignore[arg-type]
        FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5)),
        ConsoleWorker(lambda: _now(), uuid4()),
        None,
    )
    wb = MagicMock(spec=WebSocketBrowser)
    wb.deny = AsyncMock()
    wb.refuse = AsyncMock()
    crec: Any = SimpleNamespace(id=uuid4(), project_id=p_id, vm_id=uuid4(), expires_at=now + timedelta(minutes=5))
    ctarg: Any = SimpleNamespace(
        node_id=uuid4(),
        libvirt_uuid=uuid4(),
        vm_generation=1,
        protocol="vnc",
        endpoint="https://n:8443",
        pin=b"a" * 32,
    )
    await cr._connect(wb, crec, ctarg, AsyncMock(return_value=None))
    wb.deny.assert_awaited()

    assert not await cr.still_allowed(crec, ctarg, AsyncMock(return_value=None))
    cr._agents = SimpleNamespace(console=MagicMock(side_effect=AgentError("bad console")))  # type: ignore[assignment]
    await cr._connect(wb, crec, ctarg, AsyncMock(return_value=principal))
    wb.refuse.assert_awaited()

    # domain/backups.py + domain/vds.py
    assert select_prunable_backups([], retention_count=0) == []
    with pytest.raises(InvalidCronError, match="5 whitespace"):
        next_cron_run("* *", now)
    with pytest.raises(InvalidCronError, match="step must be >= 1"):
        next_cron_run("*/0 * * * *", now)
    with pytest.raises(InvalidCronError, match="out of bounds"):
        next_cron_run("5-2 * * * *", now)
    with pytest.raises(InvalidCronError, match="out of bounds"):
        next_cron_run("99 * * * *", now)
    with pytest.raises(InvalidCronError, match="no valid trigger"):
        next_cron_run("0 0 31 2 *", now)
    assert next_cron_run("0 0 * * 7", now).weekday() == 6

    for pg_kw in (
        {"name": "pg", "vlan_mode": "bad"},
        {"name": "pg", "vlan_mode": "access", "vlan_id": None},
        {"name": "pg", "vlan_mode": "access", "vlan_id": 10, "trunk_vlans": [20]},
        {"name": "pg", "vlan_mode": "trunk", "trunk_vlans": []},
        {"name": "pg", "vlan_mode": "trunk", "trunk_vlans": [5000]},
        {"name": "pg", "vlan_mode": "trunk", "trunk_vlans": [10], "vlan_id": 10},
        {"name": "pg", "vlan_mode": "trunk", "trunk_vlans": [10], "native_vlan_id": 20},
        {"name": "pg", "vlan_mode": "none", "vlan_id": 10},
        {"name": "pg", "vlan_mode": "none", "ingress_avg_kbps": 100, "ingress_peak_kbps": 50},
        {"name": "pg", "vlan_mode": "none", "egress_avg_kbps": 100, "egress_peak_kbps": 50},
    ):
        pg = SimpleNamespace(
            is_default=False,
            vlan_id=pg_kw.get("vlan_id"),
            trunk_vlans=pg_kw.get("trunk_vlans", []),
            native_vlan_id=pg_kw.get("native_vlan_id"),
            ingress_avg_kbps=pg_kw.get("ingress_avg_kbps"),
            ingress_peak_kbps=pg_kw.get("ingress_peak_kbps"),
            egress_avg_kbps=pg_kw.get("egress_avg_kbps"),
            egress_peak_kbps=pg_kw.get("egress_peak_kbps"),
            name=pg_kw["name"],
            vlan_mode=pg_kw["vlan_mode"],
        )
        with pytest.raises(ValueError):
            validate_portgroup_input(pg)  # type: ignore[arg-type]

    # image_validation.py error paths
    ws_dir = tmp_path / "iv"
    ws_dir.mkdir()
    t_timeout: Any = SimpleNamespace(info=AsyncMock(side_effect=ToolTimeoutError("slow")))
    with pytest.raises(ImageRejectedError, match="tool_timeout"):
        await normalize(t_timeout, ws_dir)
    t_fail: Any = SimpleNamespace(info=AsyncMock(side_effect=ToolFailedError(1, "bad")))
    with pytest.raises(ImageRejectedError, match="corrupt"):
        await normalize(t_fail, ws_dir)
    t_err: Any = SimpleNamespace(info=AsyncMock(side_effect=ToolError("err")))
    with pytest.raises(ImageRejectedError, match="tool_failed"):
        await normalize(t_err, ws_dir)
    with pytest.raises(ImageRejectedError, match="too_large"):
        _virtual_size({"virtual-size": 0})
    with pytest.raises(ImageRejectedError, match="invalid_metadata"):
        _format_data({"format": "qcow2", "format-specific": "bad"})


async def test_services_final_push_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = _now()
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5))
    cluster_id, node_id, node2_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool_id, pool2_id = uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="cl-fp"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=node_id,
                        cluster_id=cluster_id,
                        name="n-fp1",
                        endpoint="https://10.0.1.1:8443",
                        certificate_sha256=b"a" * 32,
                        capabilities=[
                            CAPABILITY_VM_ACTIONS,
                            CAPABILITY_LIVE_MIGRATION,
                            CAPABILITY_ONLINE_OPS,
                            CAPABILITY_FAULT_TOLERANCE,
                            CAPABILITY_STORAGE_ADMIN,
                            CAPABILITY_RETAINED_DISKS,
                        ],
                        last_seen_at=now,
                        hypervisor_received_at=now,
                    ),
                    Node(
                        id=node2_id,
                        cluster_id=cluster_id,
                        name="n-fp2",
                        endpoint="https://10.0.1.2:8443",
                        certificate_sha256=b"b" * 32,
                        capabilities=[
                            CAPABILITY_VM_ACTIONS,
                            CAPABILITY_LIVE_MIGRATION,
                            CAPABILITY_FAULT_TOLERANCE,
                            CAPABILITY_STORAGE_ADMIN,
                        ],
                        last_seen_at=now,
                        hypervisor_received_at=now,
                    ),
                ]
            )
            session.add(Project(id=project_id, name="proj-fp"))
            await session.flush()
            session.add_all(
                [
                    StoragePool(
                        id=pool_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="p-fp1",
                        type="dir",
                        state="RUNNING",
                        capacity_bytes=100 << 30,
                        allocation_bytes=10 << 30,
                        available_bytes=90 << 30,
                        first_seen_at=now,
                    ),
                    StoragePool(
                        id=pool2_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="p-fp2",
                        type="dir",
                        state="RUNNING",
                        capacity_bytes=100 << 30,
                        allocation_bytes=10 << 30,
                        available_bytes=90 << 30,
                        first_seen_at=now,
                    ),
                ]
            )
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-fp",
                    origin="provisioned",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    generation=1,
                    adopted=True,
                )
            )
            await session.flush()
            # Add a RELEASED data disk + root disk + second data disk on different pool
            session.add_all(
                [
                    VirtualDisk(
                        id=uuid4(),
                        project_id=project_id,
                        vm_id=vm_id,
                        origin_vm_id=vm_id,
                        pool_id=pool_id,
                        role="root",
                        slot=0,
                        volume_name=f"virtbyte-{vm_id}-root.qcow2",
                        capacity_bytes=10 << 30,
                        state="READY",
                    ),
                    VirtualDisk(
                        id=uuid4(),
                        project_id=project_id,
                        vm_id=vm_id,
                        origin_vm_id=vm_id,
                        pool_id=pool2_id,
                        role="data",
                        slot=1,
                        volume_name=f"virtbyte-{vm_id}-data1.qcow2",
                        capacity_bytes=5 << 30,
                        state="READY",
                    ),
                ]
            )

        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            adm.guest_state = AsyncMock(return_value="stopped")  # type: ignore[method-assign]
            comp = ComputeService(session, adm, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(policy, require_kvm=False), clock)
            mgmt = ManagementService(session, adm, comp, prov, clock)
            vm = await session.get(ManagedVm, vm_id)
            node = await session.get(Node, node_id)
            assert vm is not None and node is not None

            # ManagementLayout: owned_disk_pools, resolve_configure_attachments > MAX_DATA_DISKS
            layout = mgmt._layout
            pool_map = await layout.owned_disk_pools(vm)
            assert f"virtbyte-{vm_id}-data1.qcow2" in pool_map

            d_layout = await layout.disk_layout(vm)
            with pytest.raises(InvalidRequestError, match="exceed"):
                await layout.resolve_configure_attachments(
                    vm,
                    node,
                    d_layout,
                    Configuration(
                        vcpus=1,
                        memory_mib=512,
                        hardware=HardwareProfile(),
                        attached_disk_ids=[uuid4() for _ in range(MAX_DATA_DISKS)],
                    ),
                )

            # LiveMigrationCoordinator: stopped state refusal + _prepare_destination with AgentError & ready=False
            agents_mig: Any = SimpleNamespace(
                prepare_migration=AsyncMock(
                    side_effect=[AgentError("dest err"), SimpleNamespace(ready=False, message="no space")]
                ),
            )
            mig = LiveMigrationCoordinator(session, adm, agents_mig, ResilienceRepository(session))
            mig_req = LiveMigrateRequest(target_node_id=node2_id, expected_generation=1)
            with pytest.raises(PlacementRefusedError, match="running or paused"):
                await mig._validate_live_migration(vm, mig_req)

            n2 = await session.get(Node, node2_id)
            assert n2 is not None
            from virtbyte_backend.services.resilience.migration import MigrationRoute

            with pytest.raises(NodeUnavailableError, match="dest err"):
                await mig._prepare_destination(vm, MigrationRoute(node, n2), mig_req, [])
            with pytest.raises(PlacementRefusedError, match="no space"):
                await mig._prepare_destination(vm, MigrationRoute(node, n2), mig_req, [])

            # FaultToleranceCoordinator: _upsert_ft_pair create then update
            ft = FaultToleranceCoordinator(session, adm, clock)
            ft_req1 = FaultToleranceEnableRequest(
                secondary_node_id=node2_id, expected_generation=1, experimental_colo=True
            )
            ft_req2 = FaultToleranceEnableRequest(
                secondary_node_id=node2_id,
                expected_generation=1,
                checkpoint_interval_ms=200,
                experimental_colo=True,
            )
            p1 = await ft._upsert_ft_pair(vm, cluster_id, node2_id, ft_req1)
            p2 = await ft._upsert_ft_pair(vm, cluster_id, node2_id, ft_req2)
            assert p2.id == p1.id and p2.checkpoint_interval_ms == 200

            # OvaCoordinator: fallback read_ova_export success & AgentError
            agents_ova: Any = SimpleNamespace(
                read_ova_export=AsyncMock(side_effect=[b"OVA-BYTES", AgentError("read err")])
            )
            ova_exp = OvaExport(
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                name="ov-r",
                filename="ov-r.ova",
                state="READY",
            )
            session.add(ova_exp)
            await session.flush()
            support_ova = StorageSupport(NodeRepository(session), agents_ova, ImageStore(tmp_path / "ov"))
            ova_c = OvaCoordinator(session, adm, mgmt, support_ova)
            fname, s_it = await ova_c.stream_ova_export(project_id, vm_id, ova_exp.id)
            assert fname == "ov-r.ova" and b"".join([c async for c in s_it]) == b"OVA-BYTES"
            with pytest.raises(NodeUnavailableError, match="read err"):
                await ova_c.stream_ova_export(project_id, vm_id, ova_exp.id)

            # HotPlugCoordinator: blank disk creation + MAX_DATA_DISKS
            adm.guest_state = AsyncMock(return_value="running")  # type: ignore[method-assign]
            ctx = OperationContext("op", "r", uuid4().hex)
            hp = HotPlugCoordinator(adm, prov, ManagedVmRepository(session), StorageRepository(session))
            acc = await hp.attach_disk(
                project_id,
                vm_id,
                HotPlugDiskAttachRequest(size_gib=1, expected_generation=1),
                context=ctx,
            )
            assert not acc.replayed

            # PoolMediaCoordinator: delete_image strict non-404 raises, AgentError on upload fails image
            agents_pm: Any = SimpleNamespace(
                delete_pool_volume=AsyncMock(side_effect=AgentError("500 internal")),
                upload_pool_volume_content=AsyncMock(side_effect=AgentError("bad qcow")),
            )
            pm = PoolMediaCoordinator(session, agents=agents_pm)
            ready_img = ImageVersion(
                project_id=project_id,
                name="im1",
                source_sha256="a" * 64,
                source_bytes=4,
                state="READY",
                node_id=node_id,
                pool_uuid=pool_id,
                volume_name="im1.qcow2",
            )
            with pytest.raises(InvalidRequestError, match="500 internal"):
                await pm.delete_image(ready_img)

            async def _four() -> AsyncIterator[bytes]:
                yield b"1234"

            up_img = ImageVersion(
                project_id=project_id,
                name="im2",
                source_sha256="a" * 64,
                source_bytes=4,
                state="UPLOADING",
                node_id=node_id,
                pool_uuid=pool_id,
                volume_name="im2.qcow2",
            )
            with pytest.raises(InvalidRequestError, match="bad qcow"):
                await pm.upload_image(up_img, UploadStream(_four(), 4))
            assert up_img.state == "FAILED" and up_img.error_code == "validation_failed"

        # MediaAccess._staged_still_allowed paths
        grant = MediaGrant(
            session_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=uuid4(),
            generation=1,
            size_bytes=512,
            expires_unix_ms=9999999999999,
            staged=True,
        )
        ma = MediaAccess(db, policy, clock, 60)
        mt = MediaTarget("https://10.0.1.1:8443", b"a" * 32, grant, "op")
        assert not await ma.still_allowed(mt, Principal(user_id=None, display_name="op", platform_admin=True))
    finally:
        await db.dispose()
