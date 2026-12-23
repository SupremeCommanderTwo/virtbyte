"""
The console end to end: browser socket, backend, mTLS agent, fake VNC server.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from console_support import BASE, Rig, browser_cookies, rig
from harness import ORIGIN, Backend, LocalBackend
from sqlalchemy import select
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.typing import Origin, Subprotocol

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.models import ComputeEvent, ConsoleSession
from virtbyte_backend.services import console_relay


async def grant(local: LocalBackend, rig_: Rig) -> httpx.Response:
    return await local.post(f"{BASE}/vms/{rig_.vm_id}/console", {})


async def open_stream(
    local: LocalBackend, rig_: Rig, response: httpx.Response, *, origin: str = ORIGIN, cookies: str | None = None
) -> ClientConnection:
    path = response.json()["stream_path"]
    return await connect(
        rig_.stream_base + path,
        origin=Origin(origin),
        subprotocols=[Subprotocol("binary")],
        additional_headers={"Cookie": cookies or browser_cookies(local, dict(response.headers))},
        proxy=None,
        max_size=1 << 20,
    )


async def states(local: LocalBackend) -> list[str]:
    async with local.services.database.transaction() as session:
        return [row.state for row in await session.scalars(select(ConsoleSession))]


async def test_a_browser_reaches_the_guests_console_through_both_hops(
    local: LocalBackend, pki: Path, tmp_path: Path
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        stream = await open_stream(local, chain, response)

        banner = await stream.recv()
        await stream.send(b"\x04\x00key-event")
        echoed = await stream.recv()
        await stream.close()
        await asyncio.sleep(0.3)

    assert response.status_code == 200
    assert stream.subprotocol == "binary"
    assert banner == b"RFB 003.008\n" and echoed == b"\x04\x00key-event"
    assert bytes(chain.vnc.received) == b"\x04\x00key-event"
    assert await states(local) == ["CLOSED"]
    async with local.services.database.transaction() as session:
        actions = [e.action for e in await session.scalars(select(ComputeEvent))]
    assert actions.count("console.grant") == actions.count("console.close") == 1


async def test_the_ticket_is_only_in_an_httponly_strict_cookie(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)

    cookie = response.headers["set-cookie"]
    ticket = cookie.split(";", 1)[0].split("=", 1)[1]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
    assert f"/console-sessions/{response.json()['session_id']}" in cookie
    assert ticket not in response.text and ticket not in response.json()["stream_path"]
    assert response.headers["cache-control"] == "no-store"
    assert (response.json()["connect_within_seconds"], response.json()["max_seconds"]) == (30, 600)


async def test_a_grant_is_single_use(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        first = await open_stream(local, chain, response)
        await first.recv()
        with pytest.raises(InvalidStatus) as refused:
            await open_stream(local, chain, response)
        await first.close()

    assert refused.value.response.status_code == 403


@pytest.mark.parametrize("failure", ["origin", "no_ticket", "other_browser", "expired", "other_process"])
async def test_a_grant_redeems_only_for_the_actor_browser_and_time_it_was_made_for(
    local: LocalBackend, pki: Path, tmp_path: Path, failure: str
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        options: dict[str, object] = {}
        if failure == "origin":
            options["origin"] = "http://evil.example"
        elif failure == "no_ticket":
            options["cookies"] = browser_cookies(local, {})
        elif failure == "other_browser":
            options["cookies"] = browser_cookies(local, dict(response.headers)).replace(
                "virtbyte_operator=", "virtbyte_operator=stolen"
            )
        elif failure == "expired":
            local.clock.advance(timedelta(seconds=31))
        elif failure == "other_process":
            local.app.state.backend_id = UUID(int=1)

        with pytest.raises(InvalidStatus) as refused:
            await open_stream(local, chain, response, **options)  # type: ignore[arg-type]

    assert refused.value.response.status_code == 403
    assert await states(local) == ["GRANTED"]


async def test_a_session_in_the_wrong_project_or_unknown_is_refused(
    local: LocalBackend, pki: Path, tmp_path: Path
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        other = (await local.post("/api/v1/projects", {"name": "Other"})).json()["id"]
        path = response.json()["stream_path"].replace(BASE.rsplit("/", 1)[1], other)
        cookies = browser_cookies(local, dict(response.headers))

        with pytest.raises(InvalidStatus) as foreign:
            await connect(
                chain.stream_base + path, origin=Origin(ORIGIN), additional_headers={"Cookie": cookies}, proxy=None
            )

    assert foreign.value.response.status_code == 403


@pytest.mark.parametrize("problem", ["stopped", "no_capability", "unknown_vm"])
async def test_a_grant_is_refused_for_a_guest_or_node_that_cannot_serve(
    local: LocalBackend, pki: Path, tmp_path: Path, problem: str
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        if problem == "stopped":
            await chain.report(state="stopped")
        elif problem == "no_capability":
            await chain.report(capabilities=["vm-actions-v1"])
        target = chain.vm_id if problem != "unknown_vm" else chain.node_id

        response = await local.post(f"{BASE}/vms/{target}/console", {})

    assert response.status_code == (404 if problem == "unknown_vm" else 409)
    assert await states(local) == []


async def test_serial_grant_explains_missing_configured_device(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    from sqlalchemy import update

    from virtbyte_backend.models import ManagedVm

    async with rig(local, pki, tmp_path) as chain:
        async with local.services.database.transaction() as session:
            await session.execute(
                update(ManagedVm).where(ManagedVm.id == chain.vm_id).values(hardware={"serial_console": False})
            )

        response = await local.post(f"{BASE}/vms/{chain.vm_id}/console?protocol=serial", {})

    assert response.status_code == 409
    assert "enable it in the VM hardware settings" in response.json()["detail"]
    assert await states(local) == []


async def test_each_node_relays_a_bounded_number_of_consoles(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    async with rig(local, pki, tmp_path) as chain:
        codes = [(await grant(local, chain)).status_code for _ in range(9)]

    assert codes == [200] * 8 + [409]


async def test_the_session_survives_vm_tasks_and_metadata_changes(
    local: LocalBackend, pki: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console_relay, "RECHECK_SECONDS", 0.1)
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        stream = await open_stream(local, chain, response)
        await stream.recv()
        rename = await local.post(
            f"{BASE}/vms/{chain.vm_id}/rename", {"expected_generation": 1, "display_name": "renamed"}
        )
        assert rename.status_code == 200
        start = await local.post(
            f"{BASE}/vms/{chain.vm_id}/actions",
            {"operation": "start", "expected_generation": 2},
            headers={"Idempotency-Key": "console-task"},
        )
        assert start.status_code == 202, start.text

        await asyncio.sleep(0.35)
        await stream.send(b"console remains connected")
        assert await asyncio.wait_for(stream.recv(), 2) == b"console remains connected"
        assert await states(local) == ["ACTIVE"]
        await stream.close()

    await asyncio.sleep(0.2)
    assert await states(local) == ["CLOSED"]


@pytest.mark.parametrize("change", ["pin", "guest", "revoked", "expired"])
async def test_the_session_ends_when_connection_identity_or_authority_changes(
    local: LocalBackend, pki: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from uuid import uuid4

    from sqlalchemy import update

    from virtbyte_backend.models import ManagedVm, Node

    monkeypatch.setattr(console_relay, "RECHECK_SECONDS", 0.1)
    async with rig(local, pki, tmp_path) as chain:
        stream = await open_stream(local, chain, await grant(local, chain))
        await stream.recv()
        async with local.services.database.transaction() as session:
            if change == "pin":
                await session.execute(update(Node).where(Node.id == chain.node_id).values(certificate_sha256=b"x" * 32))
            elif change == "guest":
                await session.execute(update(ManagedVm).where(ManagedVm.id == chain.vm_id).values(libvirt_uuid=uuid4()))
            elif change == "revoked":
                await session.execute(update(Node).where(Node.id == chain.node_id).values(revoked=True))
            else:
                local.clock.advance(timedelta(minutes=11))

        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(stream.recv(), 3)

    await asyncio.sleep(0.2)
    assert await states(local) == ["CLOSED"]


async def test_an_agent_that_refuses_closes_the_browser_before_the_upgrade(
    local: LocalBackend, pki: Path, tmp_path: Path
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        await chain.libvirt.destroy_domain(chain.guest)

        with pytest.raises(InvalidStatus) as refused:
            await open_stream(local, chain, response)

    assert refused.value.response.status_code == 403
    assert await states(local) == ["CLOSED"]


async def test_a_wrong_pin_never_receives_the_grant(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    from sqlalchemy import update

    from virtbyte_backend.models import Node

    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        async with local.services.database.transaction() as session:
            await session.execute(update(Node).values(certificate_sha256=b"x" * 32))

        with pytest.raises(InvalidStatus):
            await open_stream(local, chain, response)

    assert bytes(chain.vnc.received) == b""


async def test_the_guest_ending_the_connection_ends_the_browsers(
    local: LocalBackend, pki: Path, tmp_path: Path
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        response = await grant(local, chain)
        stream = await open_stream(local, chain, response)
        await stream.recv()
        chain.vnc.drop_clients()
        with pytest.raises(ConnectionClosed):
            await stream.send(b"x" * 10)
            for _ in range(20):
                await asyncio.wait_for(stream.recv(), 1)


async def test_the_stream_endpoint_ignores_a_session_nobody_granted(
    local: LocalBackend, pki: Path, tmp_path: Path
) -> None:
    async with rig(local, pki, tmp_path) as chain:
        with pytest.raises(InvalidStatus) as refused:
            await connect(
                f"{chain.stream_base}{BASE}/console-sessions/{chain.vm_id}/stream", origin=Origin(ORIGIN), proxy=None
            )

    assert refused.value.response.status_code == 403


async def test_viewers_cannot_ask_for_a_console_and_operators_may_try(backend: Backend) -> None:
    from uuid import uuid4

    from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_VIEWER_ID
    from virtbyte_backend.models import DEFAULT_PROJECT_ID

    results: dict[str, int] = {}
    for name, role_id in (("viewer", ROLE_VIEWER_ID), ("operator", ROLE_OPERATOR_ID)):
        browser = backend.browser()
        try:
            await backend.sign_in(browser, subject=name, name=name)
            user = next(u for u in await backend.services.identity.list_users() if u.subject == name)
            await backend.services.identity.set_member(
                user.id, DEFAULT_PROJECT_ID, MembershipAssignment(role_id), actor="t"
            )
            token = (await browser.get("/auth/session")).json()["csrf_token"]
            response = await browser.post(
                f"{BASE}/vms/{uuid4()}/console", json={}, headers={"x-csrf-token": token, "origin": ORIGIN}
            )
            results[name] = response.status_code
        finally:
            await browser.aclose()

    assert results == {"viewer": 403, "operator": 404}


async def test_operator_captures_vm_screenshot_and_viewer_is_forbidden(
    local: LocalBackend, backend: Backend, pki: Path, tmp_path: Path
) -> None:
    from collections.abc import AsyncIterator as PyAsyncIterator
    from types import TracebackType
    from typing import cast

    from libvirtpy.rpc.stream import AsyncRemoteStream

    from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
    from virtbyte_backend.models import DEFAULT_PROJECT_ID

    valid_ppm = b"P6\n2 1\n255\n\xff\x00\x00\x00\xff\x00"

    class _FakeStream:
        reply = "image/x-portable-pixmap"

        async def __aenter__(self) -> _FakeStream:
            return self

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            return None

        def __aiter__(self) -> PyAsyncIterator[bytes]:
            async def _chunks() -> PyAsyncIterator[bytes]:
                yield valid_ppm

            return _chunks()

    async with rig(local, pki, tmp_path) as chain:

        async def _take_shot(domain: object, screen: int = 0, *, flags: int = 0) -> AsyncRemoteStream:
            _ = (domain, screen, flags)
            return cast(AsyncRemoteStream, _FakeStream())

        chain.libvirt.take_domain_screenshot = _take_shot  # type: ignore[method-assign]
        shot = await local.browser.get(f"{BASE}/vms/{chain.vm_id}/screenshot")
        assert shot.status_code == 200
        assert shot.headers["content-type"] == "image/png"
        assert shot.headers["cache-control"] == "no-store"
        assert shot.content.startswith(b"\x89PNG\r\n\x1a\n")

        await chain.report(state="stopped")
        stopped = await local.browser.get(f"{BASE}/vms/{chain.vm_id}/screenshot")
        assert stopped.status_code == 409

    viewer = backend.browser()
    try:
        await backend.sign_in(viewer, subject="shot-viewer", name="Viewer")
        user = next(u for u in await backend.services.identity.list_users() if u.subject == "shot-viewer")
        await backend.services.identity.set_member(
            user.id, DEFAULT_PROJECT_ID, MembershipAssignment(ROLE_VIEWER_ID), actor="t"
        )
        forbidden = await viewer.get(f"{BASE}/vms/00000000-0000-0000-0000-000000000001/screenshot")
        assert forbidden.status_code == 403
    finally:
        await viewer.aclose()
