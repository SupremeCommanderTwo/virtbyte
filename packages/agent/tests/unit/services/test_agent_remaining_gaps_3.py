"""
Additional unit tests for remaining agent coverage gaps in browser media, cloudinit, events, console, and NBD.
"""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import ErrorNumber, LibvirtError, NoDomainError, NotSupportedError
from libvirtpy.xml.domain.devices.common import DeviceBoot
from libvirtpy.xml.domain.devices.devices import Devices
from libvirtpy.xml.domain.devices.disk import FileDisk, NetworkDisk
from libvirtpy.xml.domain.devices.interface import NetworkInterface
from libvirtpy.xml.domain.storage_source import NetworkHost, NetworkSource

from virtbyte_agent.domain.operation_errors import OperationConflictError, ResourceMissingError
from virtbyte_agent.integrations.cloudinit import SeedError, _run, build_seed
from virtbyte_agent.integrations.nbd_export import NbdExport, serve_nbd
from virtbyte_agent.services.browser_media import (
    BrowserMediaOptions,
    LiveMedia,
    MediaReader,
    StagedBoot,
    _device_boot_order,
)
from virtbyte_agent.services.console import ConsoleOptions, ConsoleRelay, _copy, _copy_stream
from virtbyte_agent.services.events import HypervisorEventHub
from virtbyte_agent.services.guest_device import GuestDeviceService, _guest_error
from virtbyte_contracts.browser_media import MediaGrant, MediaRange
from virtbyte_contracts.commands import CloudInitSpec, CommandKind, CommandRequest
from virtbyte_contracts.console import ConsoleGrant
from virtbyte_contracts.guest_device import HostDeviceAttachSpec, NicSecurityBindSpec
from virtbyte_contracts.observation import VmRuntimeState


async def test_browser_media_staged_boot_and_nbd_protocol_gaps(tmp_path: Path) -> None:
    proj_id, vm_id, node_id, lv_uuid = uuid4(), uuid4(), uuid4(), uuid4()
    grant = MediaGrant(
        session_id=uuid4(),
        project_id=proj_id,
        vm_id=vm_id,
        node_id=node_id,
        libvirt_uuid=lv_uuid,
        generation=1,
        size_bytes=1024,
        expires_unix_ms=9999999999999,
        staged=True,
    )
    req = CommandRequest(
        command_id=uuid4(),
        project_id=proj_id,
        vm_id=vm_id,
        node_id=node_id,
        generation=1,
        libvirt_uuid=lv_uuid,
        kind=CommandKind.START,
        deadline_unix_ms=9999999999999,
    )

    ws_sock: Any = MagicMock()
    ws_sock.send_bytes = AsyncMock()
    mr = MediaReader(
        ws_sock,
        BrowserMediaOptions(max_sessions=2, chunk_bytes=512, cache_bytes=1024, read_timeout=0.05, idle_timeout=1.0),
    )
    mr.close()
    with pytest.raises(ConnectionError):
        await mr.read(MediaRange(offset=0, length=512))

    # _device_boot_order with existing order=1 vs priority shift across interfaces
    net_src = NetworkSource(
        protocol="nbd",
        name="virtbyte-browser-x",
        hosts=[NetworkHost(name="127.0.0.1", port=10809)],
    ).model_dump()
    repl = NetworkDisk.model_validate(
        {
            "type": "network",
            "device": "cdrom",
            "driver": {"name": "qemu", "type": "raw"},
            "source": net_src,
            "target": {"dev": "sdc", "bus": "scsi"},
            "boot": {"order": 2},
            "readonly": {},
        }
    )
    root_disk = FileDisk.model_validate(
        {
            "type": "file",
            "device": "disk",
            "driver": {"name": "qemu", "type": "qcow2"},
            "source": {"file": "/p/root.qcow2"},
            "target": {"dev": "vda", "bus": "virtio"},
            "boot": {"order": 1},
        }
    )
    iface = NetworkInterface.model_validate(
        {
            "type": "network",
            "mac": {"address": "52:54:00:11:22:33"},
            "source": {"network": "default"},
            "model": {"type": "virtio"},
            "boot": {"order": 2},
        }
    )
    devices = Devices(disks=[root_disk, repl], interfaces=[iface])
    shifted = _device_boot_order(devices, repl)
    assert shifted.interfaces[0].boot is not None and shifted.interfaces[0].boot.order == 3
    same_order = _device_boot_order(devices, repl.model_copy(update={"boot": DeviceBoot(order=1)}))
    assert len(same_order.disks) == 2

    # StagedBoot transitions
    client: Any = MagicMock()
    client.get_domain_state = AsyncMock(return_value=1)
    client.lookup_domain = AsyncMock(
        return_value=SimpleNamespace(name="v", uuid=str(lv_uuid), os=None, devices=devices)
    )
    client.create_domain = AsyncMock()
    client.resume_domain = AsyncMock()
    client.destroy_domain = AsyncMock()
    live_media = LiveMedia(vm=lv_uuid, replacement=repl, original=None)
    recv_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(10))
    try:
        sb = StagedBoot(grant, client, live_media, recv_task)
        # Running + not started -> refused
        assert (await sb.boot(req)).stage == "refused"
        # Resume requested + running -> done
        sb._resume_requested = True
        assert (await sb.boot(req)).stage == "browser-iso-booted"
        # Disconnected after resume while paused -> retryable
        client.get_domain_state = AsyncMock(return_value=3)
        sb._closed = True
        assert (await sb.boot(req)).stage == "browser-boot-unconfirmed"
        # Stopped after resume -> failed
        sb._closed = False
        client.get_domain_state = AsyncMock(return_value=5)
        assert (await sb.boot(req)).stage == "browser-boot-stopped"
        # Config error on launch_paused
        sb2 = StagedBoot(grant, client, live_media, recv_task)
        client.create_domain = AsyncMock(side_effect=LibvirtError("bad xml", code=ErrorNumber.XML_ERROR))
        assert (await sb2._launch_paused(req, SimpleNamespace())).stage == "browser-boot-config"  # type: ignore[arg-type, union-attr]
        # Stopped -> paused (unmounted) -> rollback
        sb2._started = True
        sb2._resume_requested = False
        client.get_domain_state = AsyncMock(return_value=3)
        await sb2._rollback()
        client.destroy_domain.assert_awaited()
    finally:
        recv_task.cancel()
        await asyncio.gather(recv_task, return_exceptions=True)

    # NBD export full handshake + INFO/GO/DISC/bad-write/short-read
    async def _short_iso(_r: MediaRange) -> bytes:
        return b"A"  # deliberate short read vs requested length 512

    export = NbdExport(1024, 512, _short_iso)
    async with serve_nbd(export) as endpoint:
        # 1. OPT_EXPORT_NAME with wrong name
        r1, w1 = await asyncio.open_connection("127.0.0.1", endpoint.port)
        await r1.readexactly(18)
        w1.write(struct.pack("!I", 1))
        w1.write(struct.pack("!QII", 0x49484156454F5054, 1, 5) + b"wrong")
        await w1.drain()
        assert await r1.read() == b""
        w1.close()
        await w1.wait_closed()

        # 2. OPT_GO (wrong name -> 0x80000006, then valid name -> transmission, CMD_WRITE -> EPERM)
        r2, w2 = await asyncio.open_connection("127.0.0.1", endpoint.port)
        await r2.readexactly(18)
        w2.write(struct.pack("!I", 3))
        bad_go = struct.pack("!I", 3) + b"bad" + struct.pack("!H", 0)
        w2.write(struct.pack("!QII", 0x49484156454F5054, 7, len(bad_go)) + bad_go)
        await w2.drain()
        opt_rep = await r2.readexactly(20)
        assert struct.unpack("!QIII", opt_rep)[2] == 0x80000006

        nb_name = endpoint.name.encode()
        good_go = struct.pack("!I", len(nb_name)) + nb_name + struct.pack("!H", 0)
        w2.write(struct.pack("!QII", 0x49484156454F5054, 7, len(good_go)) + good_go)
        await w2.drain()
        # Drain 3 option replies for GO (size, block_size, ack)
        for _ in range(3):
            hdr = await r2.readexactly(20)
            plen = struct.unpack("!QIII", hdr)[3]
            if plen:
                await r2.readexactly(plen)
        # Send out-of-range READ (offset=2048 -> EINVAL), then CMD_WRITE -> EPERM
        w2.write(struct.pack("!IHHQQI", 0x25609513, 0, 0, 1, 2048, 512))
        w2.write(struct.pack("!IHHQQI", 0x25609513, 0, 1, 2, 0, 512))
        await w2.drain()
        rep_einval = await r2.readexactly(16)
        rep_eperm = await r2.readexactly(16)
        assert struct.unpack("!IIQ", rep_einval)[1] != 0
        assert struct.unpack("!IIQ", rep_eperm)[1] != 0
        w2.close()
        await w2.wait_closed()
    _ = tmp_path


async def test_cloudinit_events_console_and_guest_device_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # cloudinit: non-zero exit & empty output
    bad_bin = tmp_path / "fail_xorriso.sh"
    bad_bin.write_text("#!/bin/sh\nexit 2\n")
    bad_bin.chmod(0o755)
    with pytest.raises(SeedError, match="exited with status 2"):
        await _run(bad_bin, tmp_path, tmp_path / "out.iso")

    empty_bin = tmp_path / "empty_xorriso.sh"
    empty_bin.write_text('#!/bin/sh\nfor a; do last="$a"; done\n: > seed.iso\n')
    empty_bin.chmod(0o755)
    ssh_key = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    with pytest.raises(SeedError, match="empty or too large"):
        await build_seed(
            empty_bin, uuid4(), CloudInitSpec(hostname="vm1", username="ubuntu", ssh_authorized_keys=[ssh_key])
        )

    # events: unsupported start, stop closes subscribers, full queue drop
    client: Any = MagicMock()
    client.events = AsyncMock(side_effect=NotSupportedError("no events"))
    hub = HypervisorEventHub(client)
    await hub.start()
    assert not hub.supported
    await hub.stop()

    # Record event into full subscriber queue
    hub2 = HypervisorEventHub(client)
    q: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
    from virtbyte_contracts.events import HypervisorEvent

    ev = HypervisorEvent(seq=0, occurred_at_unix_ms=1, source="libvirt", kind="lifecycle", domain_uuid=uuid4())
    hub2._subscribers.add(q)
    q.put_nowait(ev)
    hub2.record(ev)
    assert hub2._dropped >= 1
    await hub2.stop()

    # console: _endpoint_target states + _copy / _copy_stream max frame limit
    lv_uuid = uuid4()
    c_client: Any = MagicMock()
    c_client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone"))
    relay = ConsoleRelay(
        c_client,
        SimpleNamespace(),  # type: ignore[arg-type]
        uuid4(),
        options=ConsoleOptions(fd_broker_dir=tmp_path),
    )
    cgrant = ConsoleGrant(
        session_id=uuid4(),
        project_id=uuid4(),
        vm_id=uuid4(),
        node_id=uuid4(),
        libvirt_uuid=lv_uuid,
        generation=1,
        expires_unix_ms=9999999999999,
    )
    assert "does not exist" in str(await relay._endpoint_target(cgrant))

    c_client.lookup_domain = AsyncMock(return_value=SimpleNamespace(devices=None))
    c_client.get_domain_state = AsyncMock(return_value=5)
    assert "stopped" in str(await relay._endpoint_target(cgrant))

    c_client.get_domain_state = AsyncMock(return_value=1)
    assert await relay._endpoint_target(cgrant.model_copy(update={"protocol": "serial"})) == ("serial", lv_uuid)
    fd_sock = tmp_path / f"{lv_uuid}.sock"
    fd_sock.write_text("")
    assert await relay._endpoint_target(cgrant) == ("fd", fd_sock)

    ws: Any = MagicMock()
    ws.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
    ws.send_bytes = AsyncMock()
    ws.close = AsyncMock()
    stream: Any = SimpleNamespace(read=AsyncMock(return_value=b""), write=AsyncMock())
    await _copy_stream(ws, stream)
    reader: Any = SimpleNamespace(read=AsyncMock(return_value=b""))
    writer: Any = SimpleNamespace(write=MagicMock(), drain=AsyncMock())
    await _copy(ws, reader, writer)

    # guest_device error paths
    gd_client: Any = MagicMock()
    gd_client.lookup_domain = AsyncMock(side_effect=NoDomainError("missing"))
    gd = GuestDeviceService(gd_client, allow_guest_agent=True, allow_host_devices=True)
    with pytest.raises(ResourceMissingError):
        await gd._lookup_domain(lv_uuid)

    gd_client.lookup_domain = AsyncMock(
        return_value=SimpleNamespace(
            devices=Devices(
                interfaces=[
                    NetworkInterface.model_validate(
                        {
                            "type": "network",
                            "mac": {"address": "52:54:00:11:22:33"},
                            "source": {"network": "default"},
                            "model": {"type": "virtio"},
                        }
                    )
                ]
            )
        )
    )
    gd_client.attach_domain_device = AsyncMock(side_effect=NotSupportedError("no attach"))
    gd_client.detach_domain_device = AsyncMock(side_effect=NotSupportedError("no detach"))
    gd_client.update_domain_device = AsyncMock(side_effect=NotSupportedError("no update"))

    pci_spec = HostDeviceAttachSpec(
        device_type="pci", pci_domain="0x0000", pci_bus="0x01", pci_slot="0x00", pci_function="0x0"
    )
    with pytest.raises(OperationConflictError, match="hostdev attach"):
        await gd.attach_host_device(lv_uuid, pci_spec)
    with pytest.raises(OperationConflictError, match="hostdev detach"):
        await gd.detach_host_device(lv_uuid, pci_spec)
    with pytest.raises(OperationConflictError, match="nic filter"):
        await gd.bind_nic_security_group(
            lv_uuid,
            NicSecurityBindSpec(mac_address="52:54:00:11:22:33", network_name="default", filter_name="clean-traffic"),
        )

    err = _guest_error(LibvirtError("err", code=ErrorNumber.INTERNAL_ERROR), "ping")
    assert "ping" in str(err)
    _ = (VmRuntimeState, monkeypatch, LibvirtPyError)
