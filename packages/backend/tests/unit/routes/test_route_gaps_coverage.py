"""
Integration and unit tests covering remaining HTTP, upload-stream, and WebSocket route handlers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from compute_support import HOST
from fastapi import HTTPException
from harness import ORIGIN, LocalBackend, local_settings, running_backend
from starlette.requests import ClientDisconnect
from starlette.websockets import WebSocketState

from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
from virtbyte_backend.errors import UploadInterruptedError
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    IdentityUser,
    ManagedVm,
    Node,
    ProjectMembership,
)
from virtbyte_backend.routes.browser_media import _AuthorizedMedia, _verify_csrf, browser_iso
from virtbyte_backend.routes.uploads import declared_upload_length, stream_upload_body
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER
from virtbyte_contracts.agent import CAPABILITY_VM_ACTIONS
from virtbyte_contracts.observation import NodeObservation

PROJECT = DEFAULT_PROJECT_ID


async def _csrf(client: object) -> dict[str, str]:
    session = (await client.get("/auth/session")).json()  # type: ignore[attr-defined]
    return {"x-csrf-token": session["csrf_token"] or "", "origin": ORIGIN}


async def test_uploads_helpers_and_route_branches(local: LocalBackend) -> None:
    # 1. routes/uploads.py direct coverage (declared_upload_length + ClientDisconnect branches)
    req_bad = SimpleNamespace(headers={"content-length": "999"})
    with pytest.raises(HTTPException) as exc:
        declared_upload_length(req_bad, max_bytes=100)  # type: ignore[call-overload]
    assert exc.value.status_code == 400

    class _DisconnectReq:
        async def stream(self) -> AsyncIterator[bytes]:
            yield b"abc"
            raise ClientDisconnect()

    with pytest.raises(UploadInterruptedError):
        _ = [c async for c in stream_upload_body(_DisconnectReq(), domain_error_on_disconnect=True)]  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as exc2:
        _ = [c async for c in stream_upload_body(_DisconnectReq(), domain_error_on_disconnect=False)]  # type: ignore[arg-type]
    assert exc2.value.status_code == 400

    # 2. Seed VM + test vApps update/stop/snapshot, KMS/Federation routes, resilience routes, storage policy/dc routes
    csrf = await _csrf(local.browser)
    node_id = uuid4()
    async with local.services.database.transaction() as session:
        session.add(
            Node(
                id=node_id,
                cluster_id=DEFAULT_CLUSTER_ID,
                name="kvm-r",
                endpoint="https://127.0.0.1:8443",
                certificate_sha256=b"r" * 32,
            )
        )
    await local.services.nodes.record_observation(
        node_id,
        NodeObservation.model_validate(
            {
                "collected_at_unix_ms": 1_700_000_000_000,
                "capabilities": [CAPABILITY_VM_ACTIONS],
                "host": HOST,
                "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
            }
        ),
    )
    async with local.services.database.transaction() as session:
        vm = ManagedVm(
            project_id=PROJECT,
            node_id=node_id,
            libvirt_uuid=uuid4(),
            name="vm-route",
            vcpus=1,
            memory_bytes=512 << 20,
            origin="provisioned",
            adopted=True,
        )
        session.add(vm)

    # vApps routes (create, update, stop, snapshot, remove member)
    vapp_resp = await local.browser.post(
        f"/api/v1/projects/{PROJECT}/vapps",
        json={"name": "web-tier", "members": [{"vm_id": str(vm.id), "boot_order": 1}]},
        headers=csrf,
    )
    assert vapp_resp.status_code == 201, vapp_resp.text
    vapp_id = vapp_resp.json()["id"]
    assert (
        await local.browser.put(
            f"/api/v1/projects/{PROJECT}/vapps/{vapp_id}",
            json={"description": "upd", "members": [{"vm_id": str(vm.id), "boot_order": 1}]},
            headers=csrf,
        )
    ).status_code == 200
    assert (
        await local.browser.post(
            f"/api/v1/projects/{PROJECT}/vapps/{vapp_id}/stop",
            json={},
            headers={**csrf, "Idempotency-Key": "vapp-stop-1"},
        )
    ).status_code == 200
    assert (
        await local.browser.post(
            f"/api/v1/projects/{PROJECT}/vapps/{vapp_id}/snapshot",
            json={},
            headers={**csrf, "Idempotency-Key": "vapp-snap-1"},
        )
    ).status_code == 200

    # Cluster resilience routes
    assert (await local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/policy")).status_code == 200
    rp = await local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/resource-pools",
        json={"name": "pool-a", "cpu_shares": 1000, "memory_shares": 1000},
        headers=csrf,
    )
    assert rp.status_code == 201, rp.text
    assert (
        await local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/resource-pools")
    ).status_code == 200
    assert (
        await local.browser.delete(
            f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/resource-pools/{rp.json()['id']}", headers=csrf
        )
    ).status_code == 204
    assert (
        await local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/affinity-rules")
    ).status_code == 200
    assert (
        await local.browser.post(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/drs/evaluate", headers=csrf)
    ).status_code == 200
    assert (
        await local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/drs/recommendations")
    ).status_code == 200
    assert (
        await local.browser.post(
            f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/drs/recommendations/{uuid4()}/apply",
            headers={**csrf, "Idempotency-Key": "drs-1"},
        )
    ).status_code in (400, 404, 422)
    assert (
        await local.browser.post(
            f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/drs/apply-all",
            headers={**csrf, "Idempotency-Key": "drs-all-1"},
        )
    ).status_code == 200

    # KMS / Federation routes (summary, update, heartbeat, delete)
    assert (await local.browser.get("/api/v1/enterprise/federation/summary")).status_code == 200
    site = await local.browser.post(
        "/api/v1/enterprise/federation/sites",
        json={"name": "dr-site", "role": "secondary", "region": "eu-west", "api_url": "https://dr.example.com"},
        headers=csrf,
    )
    assert site.status_code == 201, site.text
    site_id = site.json()["id"]
    assert (
        await local.browser.put(
            f"/api/v1/enterprise/federation/sites/{site_id}", json={"region": "us-east"}, headers=csrf
        )
    ).status_code == 200
    assert (
        await local.browser.post(
            f"/api/v1/enterprise/federation/sites/{site_id}/heartbeat",
            json={"status": "ONLINE", "sync_lag_seconds": 0},
            headers=csrf,
        )
    ).status_code == 200
    assert (
        await local.browser.delete(f"/api/v1/enterprise/federation/sites/{site_id}", headers=csrf)
    ).status_code == 204

    # Storage pools & datastore clusters routes
    assert (await local.browser.get("/api/v1/storage/managed-pools")).status_code == 200
    assert (
        await local.browser.post(f"/api/v1/storage/clusters/{DEFAULT_CLUSTER_ID}/pools/reconcile", headers=csrf)
    ).status_code == 200
    dc = await local.browser.post(
        "/api/v1/storage/datastore-clusters",
        json={"cluster_id": str(DEFAULT_CLUSTER_ID), "name": "dc-1"},
        headers=csrf,
    )
    assert dc.status_code == 201, dc.text
    dc_id = dc.json()["id"]
    assert (await local.browser.get("/api/v1/storage/datastore-clusters")).status_code == 200
    assert (await local.browser.delete(f"/api/v1/storage/datastore-clusters/{dc_id}", headers=csrf)).status_code == 204

    # Online ops detach error routes
    assert (
        await local.browser.post(
            f"/api/v1/projects/{PROJECT}/vms/{vm.id}/hot-plug/disks/detach",
            json={"disk_id": str(uuid4()), "expected_generation": 1},
            headers={**csrf, "Idempotency-Key": "hp-d-1"},
        )
    ).status_code in (400, 404, 409)
    assert (
        await local.browser.post(
            f"/api/v1/projects/{PROJECT}/vms/{vm.id}/hot-plug/nics/detach",
            json={"slot": 1, "expected_generation": 1},
            headers={**csrf, "Idempotency-Key": "hp-n-1"},
        )
    ).status_code in (400, 404, 409)


async def test_kms_non_admin_and_browser_media_websocket_guards(database_url: str) -> None:
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            viewer = IdentityUser(
                id=uuid4(),
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="route-viewer",
                username="rviewer",
                display_name="Viewer",
                password_hash=hash_password("pw123456"),
            )
            session.add(viewer)
            await session.flush()
            session.add(ProjectMembership(user_id=viewer.id, project_id=PROJECT, role_id=ROLE_VIEWER_ID, scope="all"))

        c = backend.browser()
        try:
            login = await c.post(
                "/auth/local/login",
                json={"username": "rviewer", "password": "pw123456"},
                headers={"origin": ORIGIN},
            )
            assert login.status_code == 200, login.text

            assert (await c.get("/api/v1/enterprise/kms/keys")).status_code == 403
            assert (await c.get("/api/v1/enterprise/kms/bindings")).status_code == 403
            assert (await c.get(f"/api/v1/enterprise/kms/keys?project_id={PROJECT}")).status_code == 200
            assert (await c.get(f"/api/v1/enterprise/kms/bindings?project_id={PROJECT}")).status_code == 200
        finally:
            await c.aclose()

    # Direct routes/browser_media.py WebSocket handler unit checks (no Starlette TestClient warning)
    closed: list[tuple[int, str | None]] = []

    async def _close(code: int = 1000, reason: str | None = None) -> None:
        closed.append((code, reason))

    ws = SimpleNamespace(
        scope={"subprotocols": []},
        application_state=WebSocketState.CONNECTED,
        close=AsyncMock(side_effect=_close),
        accept=AsyncMock(),
        receive_text=AsyncMock(return_value="bad-csrf"),
        send_text=AsyncMock(),
        headers={"origin": ORIGIN},
        cookies={},
        app=SimpleNamespace(state=SimpleNamespace(media_proxy=SimpleNamespace(serve=AsyncMock()))),
    )
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    # 1. Non-admin rejected with 1008
    gate_viewer = SimpleNamespace(
        admit=AsyncMock(return_value=Principal(user_id=uuid4(), display_name="v", platform_admin=False)),
    )
    await browser_iso(
        ws,  # type: ignore[arg-type]
        PROJECT,
        uuid4(),
        4096,
        1,
        gate_viewer,  # type: ignore[arg-type]
        SimpleNamespace(virtual_media_enabled=True, virtual_media_session_seconds=60),  # type: ignore[arg-type]
        policy,
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert closed[-1][0] == 1008

    # 2. Disabled or missing agent rejected with 1008
    await browser_iso(
        ws,  # type: ignore[arg-type]
        PROJECT,
        uuid4(),
        4096,
        1,
        gate_viewer,  # type: ignore[arg-type]
        SimpleNamespace(virtual_media_enabled=False, virtual_media_session_seconds=60),  # type: ignore[arg-type]
        policy,
        None,
    )
    assert closed[-1][0] == 1008

    # 3. Admin with missing CSRF binding fails CSRF check and closes
    gate_admin = SimpleNamespace(
        admit=AsyncMock(return_value=Principal(user_id=None, display_name="admin", platform_admin=True)),
        authenticate=AsyncMock(return_value=None),
        database=SimpleNamespace(),
        clock=lambda: now,
        oidc=None,
        csrf=SimpleNamespace(verify=lambda **_kw: None),
    )
    assert await _verify_csrf(ws, gate_admin) is False  # type: ignore[arg-type]
    await browser_iso(
        ws,  # type: ignore[arg-type]
        PROJECT,
        uuid4(),
        4096,
        1,
        gate_admin,  # type: ignore[arg-type]
        SimpleNamespace(virtual_media_enabled=True, virtual_media_session_seconds=60),  # type: ignore[arg-type]
        policy,
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert (
        await _AuthorizedMedia(
            SimpleNamespace(still_allowed=AsyncMock(return_value=False)),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            gate_admin,  # type: ignore[arg-type]
            ws,  # type: ignore[arg-type]
        ).check()
        is False
    )
