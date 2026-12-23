"""
Unit tests closing coverage gaps across agent services, integrations, collectors and routes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import psutil
import pytest
from fastapi import HTTPException
from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.rpc.errors import (
    ErrorNumber,
    LibvirtError,
    NoDomainError,
    NoStoragePoolError,
    NoStorageVolumeError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml.domain import Domain, Memory, Vcpu
from libvirtpy.xml.domain.devices import Devices
from libvirtpy.xml.domain.devices.common import DeviceBoot
from libvirtpy.xml.domain.devices.disk import BlockDisk, DiskTarget, FileDisk
from libvirtpy.xml.domain.devices.interface import InterfaceMac, NetworkInterface, NetworkSourceInfo
from libvirtpy.xml.domain.os import Os, OsType
from libvirtpy.xml.domain.storage_source import BlockSource, FileSource
from libvirtpy.xml.storage import Capacity, Pool, Volume, VolumeFormat, VolumeTarget
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.websockets import WebSocketDisconnect

from virtbyte_agent.collectors import host as host_collector
from virtbyte_agent.domain.hardware import build_iso_device
from virtbyte_agent.domain.operation_errors import (
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
    UnsupportedCaptureError,
)
from virtbyte_agent.integrations import image_validator, url_pull
from virtbyte_agent.integrations.nbd_export import NbdEndpoint
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.routes import storage as storage_routes
from virtbyte_agent.services.browser_media import (
    LiveMedia,
    StagedBoot,
    _read_grant,
    _refuse,
    _send_error,
    _shift_boot,
    _stale_browser_drive,
)
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.events import HypervisorEventHub, _push_nowait
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_agent.services.iso_media import IsoMedia
from virtbyte_agent.services.lifecycle import _disk_move_refusal, _existing_cdrom_iso_path
from virtbyte_agent.services.online_ops import OnlineOpsHandler
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_agent.services.resilience import ResilienceHandler
from virtbyte_agent.services.screenshot import capture_domain_screenshot, ppm_to_png
from virtbyte_agent.services.volume_upload import VolumeUploader
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import (
    CloudInitSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    ConfigureSpec,
    DiskResizeSpec,
    ExtraNicSpec,
    FtConfigureSpec,
    HardwareProfile,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    ImageSource,
    LiveMigrateSpec,
    ProvisionSpec,
    VmCloneSpec,
)
from virtbyte_contracts.observation import VmRuntimeState
from virtbyte_contracts.resilience import HostFenceRequest, MigrationPrepareSpec
from virtbyte_contracts.storage import (
    DiskIoTuneSpec,
    DiskReclaimSpec,
    IsoSource,
    StorageSourceDiscoverSpec,
    VolumeCreateSpec,
    VolumeUploadSpec,
)


def _req(kind: CommandKind, **kwargs: object) -> CommandRequest:
    defaults: dict[str, object] = {
        "command_id": uuid4(),
        "kind": kind,
        "node_id": uuid4(),
        "project_id": uuid4(),
        "vm_id": uuid4(),
        "libvirt_uuid": uuid4(),
        "generation": 1,
        "deadline_unix_ms": 9_999_999_999_999,
    }
    defaults.update(kwargs)
    return CommandRequest(**defaults)


async def test_iso_media_change_prepare_and_cleanup_branches(tmp_path: Path) -> None:
    pool = uuid4()
    other_pool = uuid4()
    client = AsyncMock(spec=AsyncLibvirtClient)
    cache = MagicMock()
    iso_bytes = b"iso-content-xyz"
    sha = hashlib.sha256(iso_bytes).hexdigest()
    iso_file = tmp_path / "cached.iso"
    iso_file.write_bytes(iso_bytes)
    cache.verified_size.return_value = len(iso_bytes)
    cache.path.return_value = iso_file

    media = IsoMedia(client, frozenset({pool, other_pool}), cache)
    iso_spec = IsoSource(iso_id=uuid4(), sha256=sha, file_bytes=len(iso_bytes))
    cfg = ConfigureSpec(
        storage_pool_uuid=pool,
        vcpus=1,
        memory_mib=512,
        hardware=HardwareProfile(),
        data_disk_count=0,
        has_seed=False,
        iso=iso_spec,
    )
    req = _req(CommandKind.CONFIGURE, configure=cfg)

    # 1. Domain missing, invalid state, non-file cdrom, non-persistent, missing SCSI controller
    client.lookup_domain.side_effect = NoDomainError("gone")
    assert (await media.change(req, cfg)).stage == "missing"

    domain = Domain(type="kvm", name="vm1", uuid=str(req.libvirt_uuid), devices=Devices(disks=[], controllers=[]))
    client.lookup_domain.side_effect = None
    client.lookup_domain.return_value = domain
    client.get_domain_state.return_value = DomainState.CRASHED
    assert (await media.change(req, cfg)).stage == "invalid-state"

    iso_target_dev = build_iso_device(None, bus="sata").target.dev  # type: ignore[union-attr]
    # Non-file cdrom mismatch check
    client.get_domain_state.return_value = DomainState.SHUTOFF
    blk_cdrom = BlockDisk(
        type="block", device="cdrom", target=DiskTarget(dev=iso_target_dev), source=BlockSource(dev="/dev/sr0")
    )
    domain_blk = domain.model_copy(update={"devices": Devices(disks=[blk_cdrom])})
    client.lookup_domain.return_value = domain_blk
    assert (await media.change(req, cfg)).stage == "mismatch"

    # Non-persistent domain
    client.lookup_domain.return_value = domain
    client.is_domain_persistent.return_value = False
    assert (await media.change(req, cfg)).stage == "refused"

    # Active VM without SCSI controller
    client.lookup_domain.return_value = domain
    client.get_domain_state.return_value = DomainState.RUNNING
    client.is_domain_persistent.return_value = True
    assert (await media.change(req, cfg)).stage == "cdrom-missing"

    # Existing drive: LibvirtError OPERATION_FAILED with unchanged media -> iso-change-refused
    cdrom = FileDisk(device="cdrom", target=DiskTarget(dev=iso_target_dev), source=FileSource(file="/old.iso"))
    domain_cd = domain.model_copy(update={"devices": Devices(disks=[cdrom])})
    client.lookup_domain.return_value = domain_cd
    client.lookup_pool_volume.side_effect = NoStorageVolumeError("missing")
    upload_stream = AsyncMock()
    client.upload_pool_volume.return_value = upload_stream
    client.get_pool_volume_path.return_value = f"/var/lib/libvirt/images/virtbyte-{req.vm_id}-iso-{sha}.iso"
    client.update_domain_device.side_effect = LibvirtError("busy", code=ErrorNumber.OPERATION_FAILED)
    refused = await media.change(req, cfg)
    assert refused.stage == "iso-change-refused"

    # iso-unconfirmed when observed path doesn't match target
    client.update_domain_device.side_effect = None
    confirmed = await media.change(req, cfg)
    assert confirmed.stage == "iso-unconfirmed"

    # prepare() existing volume verified copy & mismatch re-upload + remove_unused
    async def _dl(_pool: UUID, _name: str) -> AsyncMock:
        dl = AsyncMock()
        chunks = [iso_bytes, b""]
        dl.read = AsyncMock(side_effect=chunks)
        return dl

    client.lookup_pool_volume.side_effect = None
    client.lookup_pool_volume.return_value = SimpleNamespace(name="v")
    client.download_pool_volume.side_effect = _dl
    assert await media.prepare(req, cfg, domain) == client.get_pool_volume_path.return_value

    # Corrupted existing volume gets deleted and re-uploaded
    async def _dl_bad(_pool: UUID, _name: str) -> AsyncMock:
        dl = AsyncMock()
        dl.read = AsyncMock(side_effect=[b"corrupt" * 10, b""])
        return dl

    client.download_pool_volume.side_effect = _dl_bad
    await media.prepare(req, cfg, domain)
    client.delete_pool_volume.assert_awaited()

    # remove_unused handles missing pool and missing volume gracefully
    old_name = f"virtbyte-{req.vm_id}-iso.iso"
    client.list_pool_volumes.side_effect = [
        NoStoragePoolError("gone"),
        [SimpleNamespace(name=old_name), SimpleNamespace(name="keep.iso")],
    ]
    client.delete_pool_volume.side_effect = NoStorageVolumeError("already gone")
    await media.remove_unused(req.vm_id, pool, None)


async def test_resilience_service_all_paths() -> None:
    client = AsyncMock(spec=AsyncLibvirtClient)
    svc_off = ResilienceHandler(client, frozenset(), allow_live_migration=False, allow_fault_tolerance=False)

    req_mig = _req(
        CommandKind.LIVE_MIGRATE,
        live_migrate=LiveMigrateSpec(
            target_node_id=uuid4(),
            target_endpoint="https://h2:8443",
            target_uri="qemu+tls://h2/system",
            target_pin_sha256_hex="0" * 64,
            dry_run=True,
        ),
    )
    assert (await svc_off.live_migrate(req_mig.model_copy(update={"live_migrate": None}))).stage == "refused"
    assert (await svc_off.live_migrate(req_mig)).stage == "refused"
    req_ft = _req(
        CommandKind.FT_CONFIGURE,
        ft_configure=FtConfigureSpec(
            action="enable",
            pair_id=uuid4(),
            secondary_node_id=uuid4(),
            secondary_endpoint="https://h2:8443",
            experimental_colo=False,
        ),
    )
    assert (await svc_off.ft_configure(req_ft.model_copy(update={"ft_configure": None}))).stage == "refused"
    assert (await svc_off.ft_configure(req_ft)).stage == "refused"

    svc = ResilienceHandler(client, frozenset(), allow_live_migration=True, allow_fault_tolerance=True)
    # Missing & non-running domain
    client.lookup_domain.side_effect = NoDomainError("nope")
    assert (await svc.live_migrate(req_mig)).stage == "missing"

    domain = Domain(type="kvm", name="vm", uuid=str(req_mig.libvirt_uuid))
    client.lookup_domain.side_effect = None
    client.lookup_domain.return_value = domain
    client.get_domain_state.return_value = DomainState.SHUTOFF
    assert (await svc.live_migrate(req_mig)).stage == "not-running"

    # Dry-run with job info NotSupportedError fallback + post_copy & encrypted flags
    client.get_domain_state.return_value = DomainState.RUNNING
    client.get_domain_job_info.side_effect = NotSupportedError("unavail")
    req_dry = _req(
        CommandKind.LIVE_MIGRATE,
        live_migrate=LiveMigrateSpec(
            target_node_id=uuid4(),
            target_endpoint="https://h2:8443",
            target_uri="qemu+tls://h2/system",
            target_pin_sha256_hex="0" * 64,
            bandwidth_mbps=500,
            max_downtime_ms=250,
            encrypted=True,
            auto_converge=True,
            post_copy=True,
            shared_storage_verified=False,
            dry_run=True,
        ),
    )
    dry_res = await svc.live_migrate(req_dry)
    assert dry_res.outcome is CommandOutcome.SUCCEEDED
    assert "job=none" in dry_res.stage

    # Actual live migration
    client.get_domain_job_info.side_effect = None
    client.get_domain_job_info.return_value = SimpleNamespace(type="bounded")
    req_live = _req(
        CommandKind.LIVE_MIGRATE,
        live_migrate=LiveMigrateSpec(
            target_node_id=uuid4(),
            target_endpoint="https://h2:8443",
            target_uri="qemu+tls://h2/system",
            target_pin_sha256_hex="0" * 64,
            bandwidth_mbps=200,
            dry_run=False,
        ),
    )
    assert (await svc.live_migrate(req_live)).outcome is CommandOutcome.SUCCEEDED
    client.migrate_domain.assert_awaited_once()

    # FT configure paths
    assert (await svc.ft_configure(req_ft)).stage == "refused"
    req_ft_failover = _req(
        CommandKind.FT_CONFIGURE,
        ft_configure=FtConfigureSpec(
            action="failover",
            pair_id=uuid4(),
            secondary_node_id=uuid4(),
            secondary_endpoint="https://h2:8443",
            experimental_colo=True,
        ),
    )
    client.lookup_domain.side_effect = NoDomainError("gone")
    assert (await svc.ft_configure(req_ft_failover)).outcome is CommandOutcome.SUCCEEDED
    req_ft_en = _req(
        CommandKind.FT_CONFIGURE,
        ft_configure=FtConfigureSpec(
            action="enable",
            pair_id=uuid4(),
            secondary_node_id=uuid4(),
            secondary_endpoint="https://h2:8443",
            experimental_colo=True,
        ),
    )
    assert (await svc.ft_configure(req_ft_en)).stage == "missing"


async def test_screenshot_and_ppm_to_png_error_paths() -> None:
    client = AsyncMock(spec=AsyncLibvirtClient)
    vm_id = uuid4()

    client.lookup_domain.side_effect = NoDomainError("nope")
    with pytest.raises(ResourceMissingError):
        await capture_domain_screenshot(client, vm_id)

    client.lookup_domain.side_effect = LibvirtError("rpc fail")
    with pytest.raises(HypervisorError):
        await capture_domain_screenshot(client, vm_id)

    client.lookup_domain.side_effect = None
    client.lookup_domain.return_value = SimpleNamespace()
    client.get_domain_state.return_value = DomainState.SHUTOFF
    with pytest.raises(OperationConflictError):
        await capture_domain_screenshot(client, vm_id)

    # Unsupported mime type & invalid PPM & truncated PPM
    client.get_domain_state.return_value = DomainState.RUNNING

    class _Stream:
        def __init__(self, reply: str, data: list[bytes]) -> None:
            self.reply = reply
            self._data = data

        async def __aenter__(self) -> _Stream:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def __aiter__(self) -> AsyncIterator[bytes]:
            async def _gen() -> AsyncIterator[bytes]:
                for item in self._data:
                    yield item

            return _gen()

    client.take_domain_screenshot.return_value = _Stream("image/x-portable-pixmap", [b"P6\n1 1\n255\n\x01\x02\x03"])
    png_data, mime = await capture_domain_screenshot(client, vm_id)
    assert mime == "image/png" and png_data.startswith(b"\x89PNG")

    client.take_domain_screenshot.return_value = _Stream("image/x-portable-pixmap", [b"P6\nbad"])
    with pytest.raises(HypervisorError):
        await capture_domain_screenshot(client, vm_id)

    client.take_domain_screenshot.return_value = _Stream("text/plain", [b"hello"])
    with pytest.raises(UnsupportedCaptureError):
        await capture_domain_screenshot(client, vm_id)

    client.take_domain_screenshot.side_effect = OperationInvalidError("no display")
    with pytest.raises(OperationConflictError):
        await capture_domain_screenshot(client, vm_id)

    with pytest.raises(ValueError, match="incomplete PPM header"):
        ppm_to_png(b"P6 1 1 255")
    with pytest.raises(ValueError, match="P6"):
        ppm_to_png(b"P3\n1 1\n255\n123")
    with pytest.raises(ValueError, match="geometry"):
        ppm_to_png(b"P6\n0 1\n255\n123")
    with pytest.raises(ValueError, match="truncated"):
        ppm_to_png(b"P6\n2 2\n255\n\x00\x01")


async def test_image_validator_and_url_pull_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _run_qemu timeout and non-zero returncode
    monkeypatch.setattr(image_validator, "TOOL_TIMEOUT_SECONDS", 0.01)

    class _TimeoutProc:
        returncode = 1

        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.sleep(0.1)
            return b"", b""

        def kill(self) -> None:
            raise ProcessLookupError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=_TimeoutProc()))
    with pytest.raises(HTTPException, match="timed out"):
        await image_validator._run_qemu("/usr/bin/qemu-img", tmp_path, "info")

    class _FailProc:
        returncode = 2

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b"corrupt disk"

    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=_FailProc()))
    with pytest.raises(HTTPException, match="corrupt disk"):
        await image_validator._run_qemu("/usr/bin/qemu-img", tmp_path, "info")

    # _run_qemu_json invalid json & non-dict json
    monkeypatch.setattr(image_validator, "_run_qemu", AsyncMock(return_value="{bad"))
    with pytest.raises(HTTPException, match="invalid qemu-img JSON"):
        await image_validator._run_qemu_json("/usr/bin/qemu-img", tmp_path, "info")
    monkeypatch.setattr(image_validator, "_run_qemu", AsyncMock(return_value="[]"))
    with pytest.raises(HTTPException, match="unexpected qemu-img"):
        await image_validator._run_qemu_json("/usr/bin/qemu-img", tmp_path, "info")

    # _write_stream overflow
    async def _big_chunks() -> AsyncIterator[bytes]:
        yield b"abcdef"

    with pytest.raises(HTTPException, match="declared size"):
        await image_validator._write_stream(tmp_path / "out.bin", _big_chunks(), limit=3)

    # _require_plain_format unsupported & dirty checks
    with pytest.raises(HTTPException, match="unsupported"):
        image_validator._require_plain_format({"format": "vmdk"})
    with pytest.raises(HTTPException, match="dirty"):
        image_validator._require_plain_format({"format": "qcow2", "dirty-flag": True})

    # url_pull helpers
    assert (
        url_pull._redirect_location(httpx.Response(302, headers={"location": "/b"}), "https://ex.com/a")
        == "https://ex.com/b"
    )
    with pytest.raises(HTTPException, match="Location"):
        url_pull._redirect_location(httpx.Response(302), "https://ex.com/a")
    with pytest.raises(HTTPException, match="HTTP 404"):
        url_pull._redirect_location(httpx.Response(404), "https://ex.com/a")

    url_pull._check_declared_length("100", 1000, 100)
    with pytest.raises(HTTPException, match="expected_bytes"):
        url_pull._check_declared_length("100", 1000, 200)
    with pytest.raises(HTTPException, match="exceeds"):
        url_pull._check_declared_length("2000", 1000, None)

    resp = httpx.Response(200, content=b"123456")
    with pytest.raises(HTTPException, match="byte limit"):
        await url_pull._write_response_chunks(resp, tmp_path / "dl.bin", 3)

    with pytest.raises(HTTPException, match="localhost"):
        await url_pull._assert_safe_url("https://localhost/file.iso", resolve_dns=False)
    await url_pull._assert_safe_url("https://example.com/file.iso", resolve_dns=False)
    with pytest.raises(HTTPException, match="cannot resolve"):
        await url_pull._assert_safe_url("https://bad.invalid/file.iso", resolve_dns=True)
    with pytest.raises(HTTPException, match="forbidden target IP"):
        await url_pull._assert_safe_url("https://169.254.169.254/latest", resolve_dns=False)


async def test_event_hub_reconnect_and_consume_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("virtbyte_agent.services.events.RECONNECT_DELAYS_SECONDS", (0.0,))
    client = AsyncMock(spec=AsyncLibvirtClient)
    hub = HypervisorEventHub(client)

    raw_event = SimpleNamespace(
        lifecycle=(SimpleNamespace(name="STOPPED"), 0),
        uuid=str(uuid4()),
        name="vm1",
        source="domain",
        kind="lifecycle",
    )

    class _Sub:
        def __init__(self, fail: bool = False) -> None:
            self.dropped = 2
            self._fail = fail

        async def __aenter__(self) -> _Sub:
            if self._fail:
                raise LibvirtError("sub fail")
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def __aiter__(self) -> AsyncIterator[object]:
            async def _gen() -> AsyncIterator[object]:
                yield raw_event
                hub._closed = True

            return _gen()

    assert await hub._consume_subscription(_Sub(fail=True)) is False  # type: ignore[arg-type]
    hub._closed = False
    assert await hub._consume_subscription(_Sub(fail=False)) is True  # type: ignore[arg-type]
    assert hub._dropped == 4

    # _run reconnect loop handles LibvirtError then unsupported -> _supported=False
    hub._closed = False
    client.events = AsyncMock(side_effect=[LibvirtError("tmp"), NotSupportedError("no events")])
    await hub._run(None)  # type: ignore[arg-type]
    assert hub._supported is False

    # Queue overflow drops oldest item cleanly
    q: asyncio.Queue[object] = asyncio.Queue(maxsize=1)
    _push_nowait(q, "a")  # type: ignore[arg-type]
    _push_nowait(q, "b")  # type: ignore[arg-type]
    assert q.get_nowait() == "b"


async def test_browser_media_helpers_and_staged_boot() -> None:
    # _shift_boot, _stale_browser_drive, _read_grant, _refuse, _send_error
    assert _shift_boot(None) is None
    assert _shift_boot(DeviceBoot(order=2)).order == 3  # type: ignore[union-attr]
    file_disk = FileDisk(device="cdrom", target=DiskTarget(dev="sda"))
    assert _stale_browser_drive(file_disk) is False

    ws = AsyncMock()
    ws.receive_text.return_value = "{not json"
    assert await _read_grant(ws) is None
    ws.send_text.side_effect = WebSocketDisconnect(code=1000)
    await _refuse(ws, "nope")
    await _send_error(ws, "err")

    # LiveMedia & StagedBoot validation and error paths
    vm_id = uuid4()
    domain = Domain(
        type="kvm",
        name="vm",
        uuid=str(vm_id),
        os=Os(type=OsType(value="hvm"), boots=[]),
        devices=Devices(disks=[FileDisk(device="disk", target=DiskTarget(dev="vda"), boot=DeviceBoot(order=1))]),
    )
    ep = NbdEndpoint(name="virtbyte-browser-1", port=12345)
    with pytest.raises(ValueError, match="empty CD-ROM or SCSI"):
        LiveMedia.prepare(domain, vm_id, ep)

    # Boot definition with per-device boot order
    empty_cd = build_iso_device(None, bus="sata")
    dom_dev_boot = domain.model_copy(
        update={
            "devices": Devices(
                disks=[empty_cd, FileDisk(device="disk", target=DiskTarget(dev="vda"), boot=DeviceBoot(order=1))]
            )
        }
    )
    lm = LiveMedia.prepare(dom_dev_boot, vm_id, ep)
    boot_dom = lm.boot_definition(dom_dev_boot)
    assert boot_dom.os is not None and boot_dom.os.boots == []

    iso_target_dev = build_iso_device(None, bus="sata").target.dev  # type: ignore[union-attr]
    # boot_definition rejects mutated drive
    changed_dom = dom_dev_boot.model_copy(
        update={
            "devices": Devices(
                disks=[
                    FileDisk(device="cdrom", target=DiskTarget(dev=iso_target_dev), source=FileSource(file="/x.iso"))
                ]
            )
        }
    )
    with pytest.raises(ValueError, match="changed"):
        lm.boot_definition(changed_dom)

    # StagedBoot start when stopped but launch fails with INVALID_ARG -> browser-boot-config
    client = AsyncMock(spec=AsyncLibvirtClient)
    client.lookup_domain.return_value = dom_dev_boot
    client.get_domain_state.return_value = DomainState.SHUTOFF
    client.create_domain.side_effect = LibvirtError("bad xml", code=ErrorNumber.INVALID_ARG)
    grant = MediaGrant(
        session_id=uuid4(),
        node_id=uuid4(),
        project_id=uuid4(),
        vm_id=vm_id,
        libvirt_uuid=vm_id,
        generation=1,
        size_bytes=1024,
        staged=True,
        expires_unix_ms=9_999_999_999_999,
    )
    recv_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(10))
    boot = StagedBoot(grant, client, lm, recv_task)
    req = _req(CommandKind.START, vm_id=vm_id, libvirt_uuid=vm_id, browser_media_session_id=grant.session_id)
    try:
        assert (await boot.boot(req)).stage == "browser-boot-config"

        # StagedBoot wrong state
        client.get_domain_state.return_value = DomainState.RUNNING
        assert (await boot.boot(req)).stage == "refused"
    finally:
        await boot.close()
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task


async def test_online_ops_and_host_collector_and_volume_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = uuid4()
    other_pool = uuid4()
    net = uuid4()
    client = AsyncMock(spec=AsyncLibvirtClient)
    ops = OnlineOpsHandler(client, frozenset({pool}), frozenset({net}))

    # Hot-plug CPU/mem error paths
    req_hp = _req(CommandKind.HOT_PLUG_CPU_MEM, hot_plug_cpu_mem=HotPlugCpuMemSpec(vcpus=2, memory_mib=1024))
    assert (await ops.hot_plug_cpu_mem(req_hp.model_copy(update={"hot_plug_cpu_mem": None}))).stage == "refused"
    client.lookup_domain.side_effect = NoDomainError("gone")
    assert (await ops.hot_plug_cpu_mem(req_hp)).stage == "missing"

    domain = Domain(
        type="kvm",
        name="vm",
        uuid=str(req_hp.libvirt_uuid),
        vcpu=Vcpu(value=1),
        memory=Memory(value=512, unit="MiB"),
        devices=Devices(
            disks=[FileDisk(device="disk", target=DiskTarget(dev="vda"), source=FileSource(file="/vda.qcow2"))],
            interfaces=[
                NetworkInterface(
                    type="network",
                    source=NetworkSourceInfo(network="def"),
                    mac=InterfaceMac(address="52:54:00:00:00:01"),
                )
            ],
        ),
    )
    client.lookup_domain.side_effect = None
    client.lookup_domain.return_value = domain
    client.get_domain_state.return_value = DomainState.SHUTOFF
    assert (await ops.hot_plug_cpu_mem(req_hp)).stage == "not-running"
    client.get_domain_state.return_value = DomainState.RUNNING
    assert (await ops.hot_plug_cpu_mem(req_hp)).outcome is CommandOutcome.SUCCEEDED

    # Hot-plug device refusal/not-approved branches & attach/detach NIC
    req_bad_pool = _req(
        CommandKind.HOT_PLUG_DEVICE,
        hot_plug_device=HotPlugDeviceSpec(action="attach_disk", storage_pool_uuid=other_pool),
    )
    assert (await ops.hot_plug_device(req_bad_pool.model_copy(update={"hot_plug_device": None}))).stage == "refused"
    assert (await ops.hot_plug_device(req_bad_pool)).stage == "not-approved"
    req_no_vol = _req(
        CommandKind.HOT_PLUG_DEVICE,
        hot_plug_device=HotPlugDeviceSpec(action="attach_disk", storage_pool_uuid=pool),
    )
    assert (await ops.hot_plug_device(req_no_vol)).stage == "refused"
    req_nic_bad = _req(
        CommandKind.HOT_PLUG_DEVICE,
        hot_plug_device=HotPlugDeviceSpec(action="attach_nic", nic=None),
    )
    assert (await ops.hot_plug_device(req_nic_bad)).stage == "refused"
    req_nic_ok = _req(
        CommandKind.HOT_PLUG_DEVICE,
        hot_plug_device=HotPlugDeviceSpec(
            action="attach_nic",
            nic=ExtraNicSpec(slot=1, network_uuid=net, mac="52:54:00:11:22:33"),
        ),
    )
    client.lookup_network.return_value = SimpleNamespace(name="default")
    assert (await ops.hot_plug_device(req_nic_ok)).outcome is CommandOutcome.SUCCEEDED

    # Disk resize running vs stopped
    resize_vol = f"virtbyte-{uuid4()}-root.qcow2"
    req_rs = _req(
        CommandKind.DISK_RESIZE,
        disk_resize=DiskResizeSpec(
            storage_pool_uuid=pool, volume_name=resize_vol, target_dev="vda", new_capacity_bytes=20 << 30
        ),
    )
    assert (await ops.resize_disk(req_rs)).outcome is CommandOutcome.SUCCEEDED
    client.resize_domain_block.assert_awaited()

    # VM clone missing & unapproved
    assert (
        await ops.clone_vm(
            _req(
                CommandKind.VM_CLONE,
                vm_clone=VmCloneSpec(
                    target_name="clone1",
                    source_vm_id=uuid4(),
                    source_pool_uuid=other_pool,
                    target_pool_uuid=pool,
                    source_root_volume=f"virtbyte-{uuid4()}-root.qcow2",
                    network_uuid=net,
                    mac="52:54:00:aa:bb:cc",
                    vcpus=1,
                    memory_mib=512,
                    disk_gib=10,
                ),
            )
        )
    ).stage == "not-approved"

    # Host collector fallback paths when /etc/os-release or /proc/cpuinfo fail to read
    monkeypatch.setattr(host_collector, "OS_RELEASE", tmp_path / "missing-os")
    monkeypatch.setattr(host_collector, "CPUINFO", tmp_path / "missing-cpu")
    assert host_collector._operating_system()
    assert host_collector._cpu_model()

    def _fake_partitions(*_a: object, **_k: object) -> list[SimpleNamespace]:
        return [SimpleNamespace(mountpoint=str(tmp_path / "nope"))]

    monkeypatch.setattr(psutil, "disk_partitions", _fake_partitions)
    assert host_collector._filesystems() == []

    # VolumeUploader error fallback in describe_volume & stream_file_to_pool
    uploader = VolumeUploader(client, None)
    with pytest.raises(InvalidOperationError):
        await uploader.upload_volume_content(
            VolumeUploadSpec(pool_uuid=pool, volume_name="../bad", declared_length=10), AsyncMock()
        )
    client.get_pool_volume_info.side_effect = LibvirtError("no info")
    client.get_pool_volume_path.side_effect = LibvirtError("no path")
    vol_xml = Volume(
        type="file",
        name="disk.qcow2",
        capacity=Capacity(value=1024, unit="bytes"),
        target=VolumeTarget(path="/p/disk.qcow2", format=VolumeFormat(type="qcow2")),
    )
    entry = await uploader.describe_volume(pool, vol_xml)
    assert entry.path == "/p/disk.qcow2" and entry.format == "qcow2"

    # stream_file_to_pool error cleanup
    src_file = tmp_path / "up.bin"
    src_file.write_bytes(b"abc")
    client.lookup_pool_volume.side_effect = None
    client.create_pool_volume.return_value = vol_xml
    bad_stream = AsyncMock()
    bad_stream.write.side_effect = LibvirtError("write err")
    client.upload_pool_volume.return_value = bad_stream
    with pytest.raises(LibvirtError):
        await uploader.stream_file_to_pool(
            "dir", VolumeUploadSpec(pool_uuid=pool, volume_name="disk.qcow2", declared_length=3), src_file
        )
    bad_stream.close.assert_awaited()


async def test_provisioner_host_lifecycle_commands_and_routes(tmp_path: Path) -> None:
    pool = uuid4()
    other_pool = uuid4()
    net = uuid4()
    client = AsyncMock(spec=AsyncLibvirtClient)
    journal = CommandJournal(tmp_path / "j")
    try:
        cache = MagicMock()
        cache.verified_size.return_value = 0
        prov = Provisioner(
            client,
            ProvisioningPolicy(frozenset({pool}), frozenset({net}), require_kvm=True),
            ProvisioningArtifacts(cache=cache, seed_builder=None),
            journal=journal,
        )
        # Missing spec, unapproved extra_nic, missing journal for attached_disks
        spec_bad_nic = ProvisionSpec(
            name="vm1",
            vcpus=1,
            memory_mib=512,
            disk_gib=10,
            storage_pool_uuid=pool,
            network_uuid=net,
            mac="52:54:00:00:00:10",
            extra_nics=[ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:00:00:11")],
        )
        req_bad_nic = _req(CommandKind.PROVISION, provision=spec_bad_nic)
        assert (await prov.provision(req_bad_nic.model_copy(update={"provision": None}))).stage == "refused"
        assert (await prov.provision(req_bad_nic)).stage == "not-approved"

        # Missing/inactive network and no-kvm
        spec_ok = ProvisionSpec(
            name="vm1",
            vcpus=1,
            memory_mib=512,
            disk_gib=10,
            storage_pool_uuid=pool,
            network_uuid=net,
            mac="52:54:00:00:00:10",
            image=ImageSource(sha256="0" * 64, file_bytes=1024, virtual_bytes=10 << 30),
            cloud_init=CloudInitSpec(
                hostname="vm1",
                username="ubuntu",
                ssh_authorized_keys=[
                    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB"
                ],
            ),
        )
        req_ok = _req(CommandKind.PROVISION, provision=spec_ok)
        client.lookup_domain.side_effect = NoDomainError("new")
        client.lookup_pool.return_value = Pool(type="dir", name="images")
        client.is_pool_active.return_value = True
        client.lookup_network.return_value = SimpleNamespace(name="default")
        client.is_network_active.return_value = False
        assert (await prov.provision(req_ok)).stage == "inactive"

        client.is_network_active.return_value = True
        client.get_capabilities.return_value = MagicMock(guests=[])
        assert (await prov.provision(req_ok)).stage == "no-kvm"

        # no-cloud-init refusal when seed_builder is None
        prov._require_kvm = False
        assert (await prov.provision(req_ok)).stage == "no-cloud-init"

        # Unsupported pool type
        client.lookup_pool.return_value = Pool(type="zfs", name="zfs0")
        assert (await prov.provision(req_ok)).stage == "refused"

        # _disk_move_refusal & _existing_cdrom_iso_path
        assert _disk_move_refusal(req_ok, live=False, state=VmRuntimeState.RUNNING) is not None
        assert _disk_move_refusal(req_ok, live=True, state=VmRuntimeState.CRASHED) is not None
        assert _disk_move_refusal(req_ok, live=True, state=VmRuntimeState.RUNNING) is None
        iso_target_dev = build_iso_device(None, bus="sata").target.dev  # type: ignore[union-attr]
        dom_cd = Domain(
            type="kvm",
            name="vm1",
            devices=Devices(
                disks=[
                    FileDisk(device="cdrom", target=DiskTarget(dev=iso_target_dev), source=FileSource(file="/a.iso"))
                ]
            ),
        )
        assert _existing_cdrom_iso_path(dom_cd) == "/a.iso"
        assert _existing_cdrom_iso_path(Domain(type="kvm", name="vm1", devices=Devices(disks=[]))) is None

        # CommandExecutor browser media reservation & stop
        exec_ = CommandExecutor(client, journal, CommandPolicy(node_id=uuid4(), concurrency=1))
        grant = MediaGrant(
            session_id=uuid4(),
            node_id=uuid4(),
            project_id=uuid4(),
            vm_id=uuid4(),
            libvirt_uuid=uuid4(),
            generation=1,
            size_bytes=512,
            expires_unix_ms=9_999_999_999_999,
        )
        assert await exec_.reserve_browser_media(grant, limit=1) == "the VM is not bound to this node"
        exec_._browser_media.add(grant.vm_id)
        exec_._journal = MagicMock(console_refusal=lambda _g: None)
        assert await exec_.reserve_browser_media(grant, limit=1) is not None
        await exec_.stop()

        # HostLifecycleService prepare_migration + fence_host
        hl = HostLifecycleService(client)
        client.list_pools.return_value = [SimpleNamespace(uuid=str(pool))]
        client.get_capabilities.side_effect = NotSupportedError("no caps")
        client.get_uri.side_effect = NotSupportedError("no uri")
        prep = await hl.prepare_migration(
            MigrationPrepareSpec(
                vm_id=uuid4(),
                libvirt_uuid=uuid4(),
                vm_name="h2",
                source_node_id=uuid4(),
                source_endpoint="https://h1:8443",
                required_pool_uuids=[other_pool],
            )
        )
        assert prep.ready is False and "missing shared pool" in (prep.message or "")
        client.list_domains.return_value = [SimpleNamespace(uuid=str(uuid4())), SimpleNamespace(uuid=str(uuid4()))]
        client.get_domain_state.side_effect = [DomainState.SHUTOFF, DomainState.RUNNING]
        fence = await hl.fence_host(HostFenceRequest(mode="shutdown", dry_run=False, reason="split"))
        assert len(fence.stopped_vms) == 1

        # Routes storage fast calls
        storage_svc = AsyncMock()
        await storage_routes.remove_storage_pool(pool, storage_svc)
        await storage_routes.list_pool_volumes(pool, storage_svc)
        await storage_routes.create_pool_volume(
            pool, VolumeCreateSpec(name="v.qcow2", capacity_bytes=1024), storage_svc
        )
        with pytest.raises(HTTPException):
            await storage_routes.delete_pool_volume(pool, "../bad", storage_svc)
        await storage_routes.delete_pool_volume(pool, "v.qcow2", storage_svc)
        req_http = Request({"type": "http", "headers": Headers({"content-length": "bad"}).raw})
        with pytest.raises(HTTPException):
            await storage_routes.upload_pool_volume(pool, "v.qcow2", req_http, storage_svc)
        with pytest.raises(HTTPException):
            await storage_routes.import_ova_to_pool(pool, req_http, storage_svc)
        await storage_routes.discover_storage_sources(StorageSourceDiscoverSpec(pool_type="netfs"), storage_svc)
        await storage_routes.apply_disk_io_tune(
            DiskIoTuneSpec(libvirt_uuid=uuid4(), device_target="vda", read_iops_sec=100), storage_svc
        )
        await storage_routes.reclaim_disk_filesystems(DiskReclaimSpec(libvirt_uuid=uuid4()), storage_svc)
    finally:
        journal.close()
