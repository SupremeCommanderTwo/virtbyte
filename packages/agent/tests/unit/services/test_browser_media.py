"""
Unit tests for transient read-only browser ISO media sessions and staged boots.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.rpc.errors import ErrorNumber, LibvirtError
from libvirtpy.xml.domain.devices.common import DeviceBoot
from libvirtpy.xml.domain.devices.disk import NetworkDisk
from libvirtpy.xml.domain.storage_source import NetworkHost, NetworkSource
from starlette.websockets import WebSocketDisconnect

from virtbyte_agent.domain.hardware import ISO_TARGET
from virtbyte_agent.domain.optical_media import installation_drive
from virtbyte_agent.integrations.nbd_export import NbdEndpoint
from virtbyte_agent.services import browser_media as bm_mod
from virtbyte_agent.services.browser_media import (
    BrowserMediaOptions,
    BrowserMediaService,
    LiveMedia,
    MediaReader,
    StagedBoot,
)
from virtbyte_contracts.browser_media import MediaGrant, MediaRange
from virtbyte_contracts.commands import CommandKind, CommandOutcome, CommandRequest

VM = uuid4()
NODE = uuid4()
PROJECT = uuid4()
GUEST = uuid4()
SESSION = uuid4()


def _options() -> BrowserMediaOptions:
    return BrowserMediaOptions(max_sessions=2, chunk_bytes=1024, cache_bytes=1024, read_timeout=0.5, idle_timeout=0.5)


def _grant(*, staged: bool = False, expires_offset: float = 60.0) -> MediaGrant:
    return MediaGrant(
        session_id=SESSION,
        node_id=NODE,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=GUEST,
        generation=1,
        size_bytes=4096,
        staged=staged,
        expires_unix_ms=int((time.time() + expires_offset) * 1000),
    )


def _start_request() -> CommandRequest:
    return CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.START,
        node_id=NODE,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=GUEST,
        generation=1,
        deadline_unix_ms=int((time.time() + 60) * 1000),
        browser_media_session_id=SESSION,
    )


async def _define_domain(
    client: AsyncLibvirtClient, *, with_cdrom: bool = True, with_os_boots: bool = True, with_device_boot: bool = False
) -> object:
    cdrom = (
        f"<disk type='file' device='cdrom'><target dev='{ISO_TARGET}' bus='scsi'/>"
        + ("<boot order='2'/>" if with_device_boot else "")
        + "<readonly/></disk>"
        if with_cdrom
        else ""
    )
    os_boots = "<boot dev='hd'/>" if with_os_boots else ""
    dev_boot = "<boot order='1'/>" if with_device_boot else ""
    ctrl = "<controller type='scsi' index='0' model='virtio-scsi'/>"
    xml = (
        f"<domain type='kvm'><name>bm</name><uuid>{GUEST}</uuid>"
        "<memory unit='MiB'>128</memory><vcpu>1</vcpu>"
        f"<os><type>hvm</type>{os_boots}</os>"
        f"<devices>{ctrl}<disk type='file' device='disk'><source file='/tmp/r.qcow2'/>"
        f"<target dev='vda' bus='virtio'/>{dev_boot}</disk>{cdrom}</devices></domain>"
    )
    await client.define_domain(xml)
    return await client.lookup_domain(GUEST)


async def test_live_media_prepare_boot_definition_and_eject() -> None:
    client = AsyncLibvirtClient(AsyncFakeTransport())
    domain = await _define_domain(client, with_cdrom=True, with_device_boot=False)
    endpoint = NbdEndpoint(port=10809, name=f"virtbyte-browser-{SESSION}")
    media = LiveMedia.prepare(domain, GUEST, endpoint)  # type: ignore[arg-type]

    boot_dom = media.boot_definition(domain)  # type: ignore[arg-type]
    assert boot_dom.os is not None and boot_dom.os.boots[0].dev == "cdrom"

    # Device-boot priority shifting branch
    dev_boot_dom = await _define_domain(client, with_cdrom=True, with_os_boots=False, with_device_boot=True)
    media_dev = LiveMedia.prepare(dev_boot_dom, GUEST, endpoint)  # type: ignore[arg-type]
    shifted = media_dev.boot_definition(dev_boot_dom)  # type: ignore[arg-type]
    assert shifted.os is not None and shifted.os.boots == []
    # Calling _device_boot_order again when already order=1 hits early return
    boot_one = media_dev.replacement.model_copy(update={"boot": DeviceBoot(order=1)})
    assert bm_mod._device_boot_order(shifted.devices, boot_one) is not None  # type: ignore[arg-type]

    # Eject when domain still has matching replacement vs changed/missing
    await client.start_domain(GUEST)
    await media.mount(client)
    await media.eject(client)
    assert installation_drive(await client.lookup_domain(GUEST)) is not None

    # No CDROM + no SCSI controller rejected
    client_empty = AsyncLibvirtClient(AsyncFakeTransport())
    await client_empty.define_domain(
        f"<domain type='kvm'><name>empty</name><uuid>{GUEST}</uuid>"
        "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os><devices/></domain>"
    )
    empty_dom = await client_empty.lookup_domain(GUEST)
    with pytest.raises(ValueError, match="empty CD-ROM or SCSI controller"):
        LiveMedia.prepare(empty_dom, GUEST, endpoint)

    # Non-empty CDROM rejected
    client_busy = AsyncLibvirtClient(AsyncFakeTransport())
    await client_busy.define_domain(
        f"<domain type='kvm'><name>busy</name><uuid>{GUEST}</uuid>"
        "<memory unit='MiB'>64</memory><vcpu>1</vcpu><os><type>hvm</type></os>"
        f"<devices><disk type='file' device='cdrom'><source file='/tmp/x.iso'/>"
        f"<target dev='{ISO_TARGET}' bus='scsi'/></disk></devices></domain>"
    )
    busy_dom = await client_busy.lookup_domain(GUEST)
    with pytest.raises(ValueError, match="eject the current"):
        LiveMedia.prepare(busy_dom, GUEST, endpoint)

    # Original None -> attach / detach branch & missing original in boot_definition
    scsi_only = LiveMedia(GUEST, media.replacement, None)
    with pytest.raises(ValueError, match="requires a configured guest"):
        scsi_only.boot_definition(domain)  # type: ignore[arg-type]
    empty_net = NetworkDisk.model_validate({"type": "network", "device": "cdrom", "target": {"dev": "sda"}})
    assert bm_mod._same_source(media.replacement, empty_net) is False
    stale = NetworkDisk.model_validate(
        {
            "type": "network",
            "device": "cdrom",
            "target": {"dev": "sda", "bus": "scsi"},
            "source": NetworkSource(
                protocol="nbd", name="virtbyte-browser-1", hosts=[NetworkHost(name="127.0.0.1", port=10809)]
            ),
            "readonly": {},
        }
    )
    assert bm_mod._stale_browser_drive(stale) is True


async def test_staged_boot_lifecycle_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    req = _start_request()
    grant = _grant(staged=True)
    client = AsyncLibvirtClient(AsyncFakeTransport())
    domain = await _define_domain(client)
    endpoint = NbdEndpoint(port=10809, name=f"virtbyte-browser-{SESSION}")
    media = LiveMedia.prepare(domain, GUEST, endpoint)  # type: ignore[arg-type]

    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    boot_disc = StagedBoot(grant, client, media, done_task)
    assert (await boot_disc.boot(req)).outcome is CommandOutcome.FAILED

    live_task = asyncio.create_task(asyncio.sleep(5))
    try:
        # Config invalid on create_domain
        async def fail_create(_dom: object, *, flags: int = 0) -> None:
            _ = flags
            raise LibvirtError("bad xml", code=ErrorNumber.XML_ERROR)

        with monkeypatch.context() as scoped:
            scoped.setattr(client, "create_domain", fail_create)
            boot_cfg = StagedBoot(grant, client, media, live_task)
            res_cfg = await boot_cfg.boot(req)
            assert res_cfg.outcome is CommandOutcome.FAILED and res_cfg.stage == "browser-boot-config"

        # Successful paused -> resume -> booted -> close
        states = iter([5, 3, 1, 1])  # shutoff, paused, running, running

        async def get_state(_id: object) -> int:
            return next(states, 1)

        with monkeypatch.context() as scoped:
            scoped.setattr(client, "get_domain_state", get_state)
            scoped.setattr(client, "create_domain", AsyncMock())
            scoped.setattr(client, "resume_domain", AsyncMock())
            boot_ok = StagedBoot(grant, client, media, live_task)
            res_ok = await boot_ok.boot(req)
            assert res_ok.outcome is CommandOutcome.SUCCEEDED
            assert boot_ok.booted.is_set()
            # Subsequent boot when already running hits early return
            res_again = await boot_ok.boot(req)
            assert res_again.stage == "browser-iso-booted"
            await boot_ok.close()

        # Resume requested then disconnected / stopped
        boot_after = StagedBoot(grant, client, media, live_task)
        boot_after._resume_requested = True
        with monkeypatch.context() as scoped:
            scoped.setattr(client, "get_domain_state", AsyncMock(return_value=5))
            res_stopped = await boot_after.boot(req)
            assert res_stopped.stage == "browser-boot-stopped"
        await boot_after.close()
        assert (await boot_after.boot(req)).stage == "browser-boot-unconfirmed"

        # Running guest refused
        boot_running = StagedBoot(grant, client, media, live_task)
        with monkeypatch.context() as scoped:
            scoped.setattr(client, "get_domain_state", AsyncMock(return_value=1))
            assert (await boot_running.boot(req)).stage == "refused"
    finally:
        live_task.cancel()
        await asyncio.gather(live_task, return_exceptions=True)


async def test_browser_media_service_serve_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    grant_live = _grant(staged=False)
    grant_staged = _grant(staged=True)

    @asynccontextmanager
    async def fake_serve_nbd(_export: object) -> AsyncIterator[NbdEndpoint]:
        yield NbdEndpoint(port=10809, name=f"virtbyte-browser-{SESSION}")

    monkeypatch.setattr(bm_mod, "serve_nbd", fake_serve_nbd)

    # 1. Invalid grant
    ws_bad = AsyncMock()
    ws_bad.receive_text.side_effect = WebSocketDisconnect()
    svc_bad = BrowserMediaService(AsyncMock(), AsyncMock(), NODE, _options())
    await svc_bad.serve(ws_bad)
    assert '"ok":false' in ws_bad.send_text.call_args.args[0]

    # 2. Expired grant
    ws_exp = AsyncMock()
    ws_exp.receive_text.return_value = _grant(expires_offset=-10.0).model_dump_json()
    await svc_bad.serve(ws_exp)
    assert "expired" in ws_exp.send_text.call_args.args[0]

    # 3. Live mount happy path + immediate disconnect
    client = AsyncLibvirtClient(AsyncFakeTransport())
    await _define_domain(client)
    await client.start_domain(GUEST)
    ws_live = AsyncMock()
    ws_live.receive_text.return_value = grant_live.model_dump_json()
    ws_live.receive_bytes.side_effect = WebSocketDisconnect()
    executor = SimpleNamespace(
        reserve_browser_media=AsyncMock(return_value=None),
        release_browser_media=lambda _vm: None,
        register_staged_media=lambda _b: None,
    )
    svc = BrowserMediaService(client, executor, NODE, _options())  # type: ignore[arg-type]
    await svc.serve(ws_live)
    sent = [c.args[0] for c in ws_live.send_text.call_args_list]
    assert any('"mounted"' in msg for msg in sent)

    # 4. Staged flow where boot.booted fires while socket stays open until disconnect
    client_stopped = AsyncLibvirtClient(AsyncFakeTransport())
    await _define_domain(client_stopped)
    ws_staged = AsyncMock()
    ws_staged.receive_text.return_value = grant_staged.model_dump_json()
    release = asyncio.Event()

    async def recv_bytes() -> bytes:
        await release.wait()
        raise WebSocketDisconnect()

    ws_staged.receive_bytes.side_effect = recv_bytes

    def reg(boot: StagedBoot) -> None:
        boot.booted.set()
        asyncio.get_running_loop().call_later(0.05, release.set)

    executor_staged = SimpleNamespace(
        reserve_browser_media=AsyncMock(return_value=None),
        release_browser_media=lambda _vm: None,
        register_staged_media=reg,
    )
    svc_staged = BrowserMediaService(client_stopped, executor_staged, NODE, _options())  # type: ignore[arg-type]
    await svc_staged.serve(ws_staged)
    sent_staged = [c.args[0] for c in ws_staged.send_text.call_args_list]
    assert any('"staged"' in msg for msg in sent_staged)
    assert any('"mounted"' in msg for msg in sent_staged)


async def test_media_reader_cache_oversize_and_error() -> None:
    ws = AsyncMock()
    ws.send_bytes.side_effect = TimeoutError("slow")
    reader = MediaReader(ws, BrowserMediaOptions(1, 1024, 512, 0.1, 0.1))
    reader._remember((0, 1024), b"x" * 1024)
    assert reader._cached_bytes == 0
    with pytest.raises(TimeoutError):
        await reader.read(MediaRange(offset=0, length=512))
    reader.close()
