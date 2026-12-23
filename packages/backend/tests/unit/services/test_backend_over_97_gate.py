"""
Targeted unit tests closing the final 60+ statements to exceed the 97% workspace coverage gate.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketState

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies.auth import SESSION_COOKIE
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vds import SwitchSecurity, SwitchSpecInput, compile_vds_network_spec
from virtbyte_backend.errors import (
    DuplicateError,
    InvalidRequestError,
    NodeNotFoundError,
    NodeUnavailableError,
    NotManagedError,
    ProjectNotFoundError,
    VmNotAdoptedError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.repositories.vapps import VappRepository
from virtbyte_backend.repositories.vds import VdsRepository
from virtbyte_backend.routes.browser_media import _verify_csrf, browser_iso
from virtbyte_backend.routes.console import WebSocketBrowser
from virtbyte_backend.schemas.online_ops import HotPlugNicAttachRequest, HotPlugNicDetachRequest
from virtbyte_backend.schemas.provisioning import CandidatePair
from virtbyte_backend.security.csrf import CsrfError
from virtbyte_backend.security.passwords import hash_password, verify_password
from virtbyte_backend.services.extensions.port import ExtensionsSupport, to_attach_spec
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.management.guards import require_live
from virtbyte_backend.services.networking.port import require_agent, require_network_host
from virtbyte_backend.services.online_ops.hot_plug_nics import HotPlugNicCoordinator
from virtbyte_backend.services.provisioning.preflight_helpers import _extra_candidate_refusal, resolve_pairs
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_contracts.agent import CAPABILITY_EVENTS
from virtbyte_contracts.commands import MAX_EXTRA_NICS
from virtbyte_contracts.events import HypervisorEvent

pytestmark = pytest.mark.asyncio


async def test_pure_guards_ports_vds_preflight_passwords_and_repos(database_url: str) -> None:
    """
    Cover small missed guard, password, repository, vDS, preflight, and NIC hot-plug branches.

    :param database_url: ephemeral PostgreSQL database URL fixture.
    """
    # 1. security/passwords.py (lines 42, 47-48, 51)
    hashed = hash_password("s3cr3t")
    assert verify_password("s3cr3t", hashed)
    assert not verify_password("s3cr3t", "invalid-format")
    assert not verify_password("s3cr3t", "scrypt$not-hex$also-not-hex")
    assert not verify_password("s3cr3t", "scrypt$aa$bb")

    # 2. services/management/guards.py (lines 39, 42)
    vm_id, project_id, node_id, net_id = uuid4(), uuid4(), uuid4(), uuid4()
    with pytest.raises(NotManagedError):
        require_live(SimpleNamespace(id=vm_id, origin="discovered", deleted_at=None, adopted=True))  # type: ignore[arg-type]
    with pytest.raises(VmNotAdoptedError):
        require_live(SimpleNamespace(id=vm_id, origin="provisioned", deleted_at=None, adopted=False))  # type: ignore[arg-type]

    # 3. services/networking/port.py (lines 109, 124, 127, 131)
    with pytest.raises(NodeUnavailableError):
        require_agent(None)
    adm_stub: Any = SimpleNamespace(require_fresh=MagicMock())
    nodes_repo_missing: Any = SimpleNamespace(get=AsyncMock(return_value=None))
    with pytest.raises(NodeNotFoundError):
        await require_network_host(nodes_repo_missing, adm_stub, node_id)
    nodes_repo_revoked: Any = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(revoked=True, capabilities=[]))
    )
    with pytest.raises(NodeUnavailableError):
        await require_network_host(nodes_repo_revoked, adm_stub, node_id)
    nodes_repo_nocap: Any = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(revoked=False, capabilities=[])))
    with pytest.raises(NodeUnavailableError):
        await require_network_host(nodes_repo_nocap, adm_stub, node_id)

    # 4. services/extensions/port.py (lines 217, 228, 231, 235, 251, 263, 293)
    ext_repo: Any = SimpleNamespace(
        get_project=AsyncMock(return_value=None),
        get_node=AsyncMock(return_value=None),
        get_vm=AsyncMock(return_value=None),
    )
    ext_sup = ExtensionsSupport(ext_repo, None)
    with pytest.raises(ProjectNotFoundError):
        await ext_sup.require_project(project_id)
    with pytest.raises(NodeNotFoundError):
        await ext_sup.require_node(node_id)
    ext_repo.get_node = AsyncMock(return_value=SimpleNamespace(revoked=True, capabilities=[]))
    with pytest.raises(NodeUnavailableError):
        await ext_sup.require_node(node_id)
    ext_repo.get_node = AsyncMock(return_value=SimpleNamespace(revoked=False, capabilities=[]))
    with pytest.raises(NodeUnavailableError):
        await ext_sup.require_node(node_id, required_capability="missing-cap")
    with pytest.raises(VmNotFoundError):
        await ext_sup.vm_and_node(project_id, vm_id)
    with pytest.raises(NodeUnavailableError):
        ext_sup.require_agent()
    usb_row: Any = SimpleNamespace(capability="usb_device", vendor_id="0x1234", product_id="0x5678")
    usb_spec = to_attach_spec(usb_row, managed=True, driver_name="vfio")
    assert usb_spec.device_type == "usb" and usb_spec.usb_vendor_id == "0x1234"

    # 5. domain/vds.py compile_vds_network_spec ("nat" and "isolated")
    sec = SwitchSecurity(False, False, False)
    nat_switch = SwitchSpecInput(name="vds-nat", switch_type="nat", bridge_name="virbr-nat", mtu=1500, security=sec)
    iso_switch = SwitchSpecInput(
        name="vds-iso", switch_type="isolated", bridge_name="virbr-iso", mtu=1500, security=sec
    )
    assert compile_vds_network_spec(nat_switch, []).forward_mode == "nat"
    assert compile_vds_network_spec(iso_switch, []).forward_mode == "isolated"

    # 6. preflight_helpers.py (lines 99, 106-110, 200)
    p1_id, p2_id, n1_id = uuid4(), uuid4(), uuid4()
    pools_map: Any = {
        p1_id: SimpleNamespace(id=p1_id, node_id=node_id, type="dir"),
        p2_id: SimpleNamespace(id=p2_id, node_id=uuid4(), type="rbd"),
    }
    nets_map: Any = {n1_id: SimpleNamespace(id=n1_id, node_id=node_id)}
    assert resolve_pairs([CandidatePair(storage_pool_id=uuid4(), network_id=n1_id)], pools_map, nets_map) == []
    assert len(resolve_pairs([], pools_map, nets_map)) == 1
    bad_policy: Any = SimpleNamespace(pool_types=["netfs"])
    assert "storage policy" in (
        _extra_candidate_refusal(
            SimpleNamespace(capabilities=[]),  # type: ignore[arg-type]
            pools_map[p1_id],
            policy=bad_policy,
            required_pool_id=None,
        )
        or ""
    )

    # 7. hot_plug_nics.py (lines 97, 103, 107, 111, 162, 172)
    task_stub: Any = SimpleNamespace(
        id=uuid4(),
        project_id=project_id,
        vm_id=vm_id,
        command={"x": 1},
    )
    vm_obj: Any = SimpleNamespace(
        id=vm_id,
        node_id=node_id,
        origin="provisioned",
        deleted_at=None,
        adopted=True,
        generation=1,
        hardware={},
    )
    hp_adm: Any = SimpleNamespace(
        lock_project=AsyncMock(),
        lock_vm=AsyncMock(return_value=vm_obj),
        replayed=AsyncMock(side_effect=[task_stub, None, None, None, task_stub, None, None]),
        ready_node=AsyncMock(return_value=SimpleNamespace(id=node_id)),
    )
    hp_storage: Any = SimpleNamespace(
        vm_ports=AsyncMock(return_value=[]),
        network=AsyncMock(return_value=None),
    )
    hp_nics = HotPlugNicCoordinator(hp_adm, MagicMock(), hp_storage)
    attach_req = HotPlugNicAttachRequest(expected_generation=1)
    detach_req = HotPlugNicDetachRequest(slot=2, expected_generation=1)
    ctx = OperationContext("op", "r", "k")

    assert (await hp_nics.attach_nic(project_id, vm_id, attach_req, context=ctx)).replayed
    with pytest.raises(NotManagedError):
        await hp_nics.attach_nic(project_id, vm_id, attach_req, context=ctx)
    hp_storage.vm_ports = AsyncMock(
        return_value=[
            SimpleNamespace(slot=i, network_id=net_id, mac="52:54:00:00:00:01") for i in range(MAX_EXTRA_NICS + 1)
        ]
    )
    with pytest.raises(InvalidRequestError):
        await hp_nics.attach_nic(project_id, vm_id, attach_req, context=ctx)
    hp_storage.vm_ports = AsyncMock(return_value=[SimpleNamespace(slot=0, network_id=net_id, mac="52:54:00:00:00:01")])
    with pytest.raises(NotManagedError):
        await hp_nics.attach_nic(project_id, vm_id, attach_req, context=ctx)

    assert (await hp_nics.detach_nic(project_id, vm_id, detach_req, context=ctx)).replayed
    with pytest.raises(InvalidRequestError):
        await hp_nics.detach_nic(project_id, vm_id, detach_req, context=ctx)
    hp_storage.vm_ports = AsyncMock(return_value=[SimpleNamespace(slot=2, network_id=net_id, mac="52:54:00:00:00:02")])
    with pytest.raises(NotManagedError):
        await hp_nics.detach_nic(project_id, vm_id, detach_req, context=ctx)

    # 8. repositories/vapps.py & repositories/vds.py empty + DuplicateError paths
    err_session: Any = SimpleNamespace(
        add=MagicMock(),
        flush=AsyncMock(side_effect=IntegrityError("dup", {}, Exception("dup"))),
    )
    vapp_repo = VappRepository(err_session)
    assert await vapp_repo.list_members_with_vms([]) == []
    assert await vapp_repo.project_vms_by_ids(project_id, []) == {}
    with pytest.raises(DuplicateError):
        await vapp_repo.add_vapp(SimpleNamespace(name="dup-vapp"))  # type: ignore[arg-type]
    with pytest.raises(DuplicateError):
        await vapp_repo.flush()

    vds_repo = VdsRepository(err_session)
    assert await vds_repo.list_portgroups([]) == []
    assert await vds_repo.list_host_states([]) == []
    with pytest.raises(DuplicateError):
        await vds_repo.add_switch(SimpleNamespace(name="dup-sw"))  # type: ignore[arg-type]
    with pytest.raises(DuplicateError):
        await vds_repo.add_portgroup(SimpleNamespace(name="dup-pg"))  # type: ignore[arg-type]

    # 9. routes/browser_media.py _verify_csrf & browser_iso failure closes
    gate_fail: Any = SimpleNamespace(
        oidc=SimpleNamespace(cookie_name="vb_oidc"),
        csrf=SimpleNamespace(verify=MagicMock(side_effect=CsrfError("bad"))),
        admit=AsyncMock(return_value=Principal(user_id=None, display_name="op", platform_admin=True)),
        database=Database(database_url),
        clock=lambda: datetime.now(UTC),
    )
    try:
        ws_nobind: Any = MagicMock(headers={"origin": "https://app"}, cookies={})
        assert not await _verify_csrf(ws_nobind, gate_fail)

        ws_long: Any = MagicMock(
            headers={"origin": "https://app"},
            cookies={SESSION_COOKIE: "b1"},
            receive_text=AsyncMock(return_value="x" * 600),
        )
        assert not await _verify_csrf(ws_long, gate_fail)

        ws_bad_csrf: Any = MagicMock(
            headers={"origin": "https://app"},
            cookies={SESSION_COOKIE: "b1"},
            receive_text=AsyncMock(return_value="tok"),
        )
        assert not await _verify_csrf(ws_bad_csrf, gate_fail)

        ws_iso_deny: Any = MagicMock(
            headers={"origin": "https://app"},
            cookies={},
            scope={},
            application_state=WebSocketState.CONNECTED,
            accept=AsyncMock(),
            close=AsyncMock(),
            send_text=AsyncMock(),
            send_bytes=AsyncMock(),
            receive=AsyncMock(
                side_effect=[{"type": "websocket.receive", "bytes": b"ab"}, {"type": "websocket.disconnect"}]
            ),
        )
        wb = WebSocketBrowser(ws_iso_deny)
        assert await wb.receive_frame() == b"ab"
        assert await wb.receive_frame() is None
        await wb.send_frame(b"xy")
        await wb.send_status("{}")
        ws_conn: Any = MagicMock(application_state=WebSocketState.CONNECTING, close=AsyncMock())
        await WebSocketBrowser(ws_conn).refuse("nope")
        settings_ok: Any = SimpleNamespace(virtual_media_enabled=True, virtual_media_session_seconds=60)
        policy_ok: Any = SimpleNamespace()
        await browser_iso(
            ws_iso_deny,
            project_id,
            vm_id,
            512,
            1,
            gate_fail,
            settings_ok,
            policy_ok,
            SimpleNamespace(),  # type: ignore[arg-type]
        )
        ws_iso_deny.close.assert_awaited()
    finally:
        await gate_fail.database.dispose()


async def test_event_watcher_reconcile_supervise_and_refresh_error(database_url: str) -> None:
    """
    Cover reconcile_streams task cancellation/creation, _supervise error handling, and _refresh_node exceptions.

    :param database_url: ephemeral PostgreSQL database URL fixture.
    """
    db = Database(database_url)
    try:
        bus = LiveEventBus()
        n1, c1 = uuid4(), uuid4()
        failing_refresher: Any = SimpleNamespace(poll_node=AsyncMock(side_effect=RuntimeError("poll failed")))

        class _Streamer:
            def stream_events(self, endpoint: str, *, pin: bytes, after_seq: int = 0) -> Any:
                raise AgentError(f"offline {endpoint} {len(pin)} {after_seq}")

        watcher = HypervisorEventWatcher(
            db,
            _Streamer(),
            bus,
            EventWatcherOptions(refresher=failing_refresher, sync_interval=0.01, refresh_debounce_seconds=0.01),
        )

        # Put a finished task and an obsolete task into _streams before reconciling
        done_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(0))
        await done_task
        stale_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(10))
        watcher._streams[n1] = done_task
        watcher._streams[uuid4()] = stale_task

        from virtbyte_backend.models import Cluster, Node

        async with db.transaction() as session:
            session.add(Cluster(id=c1, name="cl-ew"))
            await session.flush()
            session.add(
                Node(
                    id=n1,
                    cluster_id=c1,
                    name="node-ew",
                    endpoint="https://n1:8443",
                    certificate_sha256=b"a" * 32,
                    capabilities=[CAPABILITY_EVENTS],
                    last_seen_at=datetime.now(UTC),
                    hypervisor_received_at=datetime.now(UTC),
                )
            )

        await watcher.reconcile_streams()
        await asyncio.sleep(0.03)

        # Trigger _refresh_node error path via urgent event
        await watcher.ingest_node_event(
            node_id=n1,
            cluster_id=c1,
            event=HypervisorEvent(seq=1, source="domain", kind="lifecycle", lifecycle="started", occurred_at_unix_ms=1),
            refresh=True,
        )
        await asyncio.sleep(0.05)

        # Test _consume_node_events closing mid-stream
        watcher._closed.set()

        async def _two_events() -> Any:
            yield HypervisorEvent(seq=2, source="domain", kind="lifecycle", lifecycle="stopped", occurred_at_unix_ms=2)

        await watcher._consume_node_events(n1, c1, _two_events())
        assert n1 not in watcher._cursors

        await watcher.stop()
    finally:
        await db.dispose()
