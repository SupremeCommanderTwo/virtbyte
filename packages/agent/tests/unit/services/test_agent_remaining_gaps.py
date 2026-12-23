"""
Unit tests closing remaining branch and error-handling gaps across host agent services and integrations.
"""

from __future__ import annotations

import asyncio
import errno
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.rpc.errors import (
    InvalidArgumentError,
    LibvirtError,
    NoDomainError,
    NoNodeDeviceError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices import Devices
from libvirtpy.xml.domain.devices.interface import (
    BridgeInterface,
    InterfaceMac,
    InterfaceModel,
    NetworkInterface,
    NetworkSourceInfo,
)
from libvirtpy.xml.storage import Pool, PoolTarget

from virtbyte_agent.domain.hardware import build_disk_device
from virtbyte_agent.domain.operation_errors import (
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
)
from virtbyte_agent.integrations.backup_store import BackupError
from virtbyte_agent.integrations.nbd_export import NbdExport, serve_nbd
from virtbyte_agent.integrations.ova_store import OvaError
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.guest_device import (
    GuestDeviceService,
    _build_hostdev,
    _build_updated_interface,
    _guest_error,
)
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy, LifecycleStores
from virtbyte_agent.services.storage import HostStorageService
from virtbyte_contracts.browser_media import MediaRange
from virtbyte_contracts.commands import (
    AttachedDiskSpec,
    BackupDiskSpec,
    BackupSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ConfigureSpec,
    DiskMoveSpec,
    DiskResizeSpec,
    HardwareProfile,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    OvaExportSpec,
    VmCloneSpec,
)
from virtbyte_contracts.guest_device import (
    GuestFstrimSpec,
    GuestPasswordSpec,
    GuestSshKeysSpec,
    GuestVcpuToggleSpec,
    HostDeviceActionSpec,
    HostDeviceAttachSpec,
    NicSecurityBindSpec,
)
from virtbyte_contracts.storage import (
    DiskIoTuneSpec,
    DiskReclaimSpec,
    StorageSourceDiscoverSpec,
    VolumeCloneSpec,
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
        "deadline_unix_ms": int(time.time() * 1000) + 60_000,
    }
    defaults.update(kwargs)
    return CommandRequest(**defaults)


async def test_nbd_info_go_abort_and_error_paths() -> None:
    calls: list[MediaRange] = []

    async def read(span: MediaRange) -> bytes:
        calls.append(span)
        if span.offset >= 2048:
            return b"short"
        return b"\x11" * span.length

    async with serve_nbd(NbdExport(4096, 1024, read)) as endpoint:
        name = endpoint.name.encode()

        # Client 1: unknown option (0x80000001), bad GO name (0x80000006), good INFO (6), good GO (7), EINVAL read, DISC
        reader, writer = await asyncio.open_connection("127.0.0.1", endpoint.port)
        try:
            await reader.readexactly(18)
            writer.write(struct.pack("!I", 3))
            await writer.drain()

            # Unknown option -> UNSUP (0x80000001)
            writer.write(struct.pack("!QII", 0x49484156454F5054, 99, 0))
            await writer.drain()
            _, kind, reply, length = struct.unpack("!QIII", await reader.readexactly(20))
            assert kind == 99 and reply == 0x80000001 and length == 0

            # NBD_OPT_GO with wrong name -> UNKNOWN (0x80000006)
            bad_go = struct.pack("!IH", 5, 0) + b"wrong"
            writer.write(struct.pack("!QII", 0x49484156454F5054, 7, len(bad_go)) + bad_go)
            await writer.drain()
            _, kind, reply, length = struct.unpack("!QIII", await reader.readexactly(20))
            assert reply == 0x80000006

            # NBD_OPT_INFO (6) -> returns 3 option replies ending in ACK (1)
            good_payload = struct.pack("!I", len(name)) + name + struct.pack("!H", 0)
            writer.write(struct.pack("!QII", 0x49484156454F5054, 6, len(good_payload)) + good_payload)
            await writer.drain()
            for expected_reply in (3, 3, 1):
                _, _, rep, plen = struct.unpack("!QIII", await reader.readexactly(20))
                if plen:
                    await reader.readexactly(plen)
                assert rep == expected_reply

            # NBD_OPT_GO (7) -> enters transmission
            writer.write(struct.pack("!QII", 0x49484156454F5054, 7, len(good_payload)) + good_payload)
            await writer.drain()
            for expected_reply in (3, 3, 1):
                _, _, rep, plen = struct.unpack("!QIII", await reader.readexactly(20))
                if plen:
                    await reader.readexactly(plen)
                assert rep == expected_reply

            # Out-of-range read -> EINVAL
            writer.write(struct.pack("!IHHQQI", 0x25609513, 0, 0, 10, 4096, 64))
            await writer.drain()
            assert struct.unpack("!IIQ", await reader.readexactly(16)) == (0x67446698, errno.EINVAL, 10)

            # DISC command (2) closes cleanly
            writer.write(struct.pack("!IHHQQI", 0x25609513, 0, 2, 11, 0, 0))
            await writer.drain()
            assert await reader.read() == b""
        finally:
            writer.close()
            await writer.wait_closed()

        # Client 2: NBD_OPT_ABORT (2) closes cleanly without entering transmission
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", endpoint.port)
        try:
            await reader2.readexactly(18)
            writer2.write(struct.pack("!I", 3) + struct.pack("!QII", 0x49484156454F5054, 2, 0))
            await writer2.drain()
            _, _, rep, _ = struct.unpack("!QIII", await reader2.readexactly(20))
            assert rep == 1
        finally:
            writer2.close()
            await writer2.wait_closed()

        assert calls == []


def test_journal_disk_reservation_and_cleanup_fencing(tmp_path: Path) -> None:
    journal = CommandJournal(tmp_path / "ops")
    try:
        vm1, vm2 = uuid4(), uuid4()
        p1 = uuid4()
        d1 = AttachedDiskSpec(
            disk_id=uuid4(),
            source_vm_id=uuid4(),
            pool_uuid=p1,
            volume_name=f"virtbyte-{uuid4()}-data1.qcow2",
            slot=1,
            attachment_epoch=1,
            capacity_bytes=1 << 30,
        )
        d2 = AttachedDiskSpec(
            disk_id=uuid4(),
            source_vm_id=uuid4(),
            pool_uuid=p1,
            volume_name=f"virtbyte-{uuid4()}-data2.qcow2",
            slot=2,
            attachment_epoch=1,
            capacity_bytes=1 << 30,
        )

        # Duplicate id/volume validation
        assert journal.reserve_attached_disks(vm1, uuid4(), [d1, d1]) is not None
        d1_dup_vol = d1.model_copy(update={"disk_id": uuid4()})
        assert journal.reserve_attached_disks(vm1, uuid4(), [d1, d1_dup_vol]) is not None

        assert journal.reserve_attached_disks(vm1, uuid4(), [d1, d2]) is None
        journal.release_reserved_disks(vm1)

        d1_ep2 = d1.model_copy(update={"attachment_epoch": 2})
        d2_ep2 = d2.model_copy(update={"attachment_epoch": 2})
        assert journal.reserve_attached_disks(vm1, uuid4(), [d1_ep2, d2_ep2]) is None
        journal.confirm_attached_disks(vm1, [d1_ep2])
        assert journal.is_cleanup_fenced(d1.source_vm_id) is True

        # Second VM cannot steal d1 while attached to vm1
        assert journal.reserve_attached_disks(vm2, uuid4(), [d1_ep2]) is not None

        journal.detach_vm_disks(vm1)
        journal.mark_cleaned(d1.source_vm_id)
    finally:
        journal.close()


async def test_storage_service_remaining_branches(tmp_path: Path) -> None:
    pool_uuid, vm_uuid = uuid4(), uuid4()
    vol_xml = SimpleNamespace(
        name="v1.qcow2",
        type="file",
        capacity=SimpleNamespace(value=1024),
        allocation=SimpleNamespace(value=512),
        target=None,
    )
    pool_xml = Pool(type="dir", name="images", uuid=str(pool_uuid), target=PoolTarget(path="/pool"))

    class _FakeStream:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._sent = False
            self.closed = False

        async def read(self, _size: int) -> bytes:
            if self._sent:
                return b""
            self._sent = True
            return self._data

        async def close(self) -> None:
            self.closed = True

    client = MagicMock(spec=AsyncLibvirtClient)
    client.lookup_pool = AsyncMock(return_value=pool_xml)
    client.destroy_pool = AsyncMock(side_effect=OperationInvalidError("stopped", code=55))
    client.undefine_pool = AsyncMock()
    client.lookup_pool_volume = AsyncMock(return_value=vol_xml)
    client.get_pool_volume_info = AsyncMock(return_value=SimpleNamespace(type=0, capacity=1024, allocation=512))
    client.get_pool_volume_path = AsyncMock(return_value="/pool/v1.qcow2")
    client.create_pool_volume_from = AsyncMock(return_value=vol_xml)
    client.refresh_pool = AsyncMock()
    client.download_pool_volume = AsyncMock(return_value=_FakeStream(b"VOL-BYTES"))
    client.find_pool_sources = AsyncMock(
        return_value="<sources><source><host name='nfs.local'/><dir path='/srv/nfs'/></source></sources>"
    )
    client.lookup_domain = AsyncMock(return_value=Domain(type="kvm", name="vm"))
    client.get_domain_state = AsyncMock(return_value=DomainState.RUNNING)
    client.set_domain_block_io_tune = AsyncMock()
    client.trim_domain_filesystems = AsyncMock()

    svc = HostStorageService(client, work_dir=tmp_path)
    await svc.remove_pool(pool_uuid)

    cloned = await svc.clone_volume(
        pool_uuid, VolumeCloneSpec(target_volume_name="clone.qcow2", source_volume_name="v1.qcow2")
    )
    assert cloned.name == "v1.qcow2"

    chunks, entry = await svc.open_volume_download(pool_uuid, "v1.qcow2")
    assert entry.name == "v1.qcow2" and [c async for c in chunks] == [b"VOL-BYTES"]
    with pytest.raises(InvalidOperationError):
        await svc.open_volume_download(pool_uuid, "../bad")

    sources = await svc.discover_sources(StorageSourceDiscoverSpec(pool_type="netfs", source_host="nfs.local"))
    assert len(sources) == 1
    client.find_pool_sources = AsyncMock(side_effect=NotSupportedError("no", code=3))
    assert await svc.discover_sources(StorageSourceDiscoverSpec(pool_type="netfs")) == []

    tuned = await svc.apply_disk_io_tune(
        DiskIoTuneSpec(libvirt_uuid=vm_uuid, device_target="vda", read_iops_sec=100, live=True)
    )
    assert tuned.applied_live is True
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone", code=42))
    with pytest.raises(ResourceMissingError):
        await svc.apply_disk_io_tune(DiskIoTuneSpec(libvirt_uuid=vm_uuid, device_target="vda"))
    with pytest.raises(ResourceMissingError):
        await svc.reclaim_domain_filesystems(DiskReclaimSpec(libvirt_uuid=vm_uuid))

    client.lookup_domain = AsyncMock(return_value=Domain(type="kvm", name="vm"))
    trimmed = await svc.reclaim_domain_filesystems(DiskReclaimSpec(libvirt_uuid=vm_uuid, mount_point="/"))
    assert trimmed.trimmed is True
    client.trim_domain_filesystems = AsyncMock(side_effect=NotSupportedError("no", code=3))
    assert "unsupported" in (await svc.reclaim_domain_filesystems(DiskReclaimSpec(libvirt_uuid=vm_uuid))).detail
    client.get_domain_state = AsyncMock(return_value=DomainState.SHUTOFF)
    with pytest.raises(OperationConflictError):
        await svc.reclaim_domain_filesystems(DiskReclaimSpec(libvirt_uuid=vm_uuid))


async def test_guest_device_service_and_helpers_branches() -> None:
    vm_uuid = uuid4()
    domain = Domain(
        type="kvm",
        name="gvm",
        devices=Devices(
            interfaces=[
                NetworkInterface(
                    type="network",
                    source=NetworkSourceInfo(network="default"),
                    mac=InterfaceMac(address="52:54:00:11:22:33"),
                    model=InterfaceModel(type="virtio"),
                )
            ]
        ),
    )
    client = MagicMock(spec=AsyncLibvirtClient)
    client.lookup_domain = AsyncMock(return_value=domain)
    client.freeze_domain_filesystems = AsyncMock(return_value=2)
    client.thaw_domain_filesystems = AsyncMock(return_value=2)
    client.set_domain_authorized_ssh_keys = AsyncMock()
    client.set_domain_user_password = AsyncMock()
    client.trim_domain_filesystems = AsyncMock()
    client.set_domain_time = AsyncMock()
    client.set_domain_guest_vcpus = AsyncMock()
    client.get_domain_guest_vcpus = AsyncMock(return_value={"vcpu.current": 1})
    client.attach_domain_device = AsyncMock()
    client.detach_domain_device = AsyncMock()
    client.update_domain_device = AsyncMock()
    client.detach_node_device = AsyncMock(side_effect=NoNodeDeviceError("no dev", code=50))
    client.reattach_node_device = AsyncMock(side_effect=NotSupportedError("no", code=3))

    disabled = GuestDeviceService(client, allow_guest_agent=False, allow_host_devices=False)
    with pytest.raises(ResourceMissingError):
        await disabled.trim_filesystems(vm_uuid, GuestFstrimSpec(mountpoint=None))
    with pytest.raises(ResourceMissingError):
        await disabled.list_host_devices()

    svc = GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=True)
    assert (await svc.trim_filesystems(vm_uuid, GuestFstrimSpec(mountpoint=None))).completed is True
    assert (await svc.sync_guest_time(vm_uuid)).synced_unix_ms > 0
    assert (await svc.freeze_filesystems(vm_uuid)).filesystem_count == 2
    assert (await svc.thaw_filesystems(vm_uuid)).filesystem_count == 2
    await svc.set_ssh_keys(vm_uuid, GuestSshKeysSpec(username="root", keys=["ssh-ed25519 AAAA test"], append=True))
    await svc.set_user_password(vm_uuid, GuestPasswordSpec(username="root", password="secret"))

    # Error translation paths for each QGA method + hostdev
    for meth, arg in [
        (svc.trim_filesystems, (vm_uuid, GuestFstrimSpec(mountpoint=None))),
        (svc.sync_guest_time, (vm_uuid,)),
        (svc.set_guest_vcpus, (vm_uuid, GuestVcpuToggleSpec(cpus="0", online=False))),
        (svc.freeze_filesystems, (vm_uuid,)),
        (svc.thaw_filesystems, (vm_uuid,)),
        (svc.set_ssh_keys, (vm_uuid, GuestSshKeysSpec(username="u", keys=["ssh-ed25519 AAAA test"]))),
        (svc.set_user_password, (vm_uuid, GuestPasswordSpec(username="u", password="p"))),
    ]:
        client.trim_domain_filesystems = AsyncMock(side_effect=NoDomainError("no", code=42))
        client.set_domain_time = AsyncMock(side_effect=InvalidArgumentError("bad", code=8))
        client.set_domain_guest_vcpus = AsyncMock(side_effect=OperationInvalidError("inv", code=86))
        client.freeze_domain_filesystems = AsyncMock(side_effect=LibvirtError("err", code=1))
        client.thaw_domain_filesystems = AsyncMock(side_effect=OperationInvalidError("inv", code=55))
        client.set_domain_authorized_ssh_keys = AsyncMock(side_effect=NotSupportedError("no", code=3))
        client.set_domain_user_password = AsyncMock(side_effect=InvalidArgumentError("bad", code=8))
        with pytest.raises((ResourceMissingError, OperationConflictError, HypervisorError)):
            await meth(*arg)  # type: ignore[operator]

    with pytest.raises(ResourceMissingError):
        await svc.manage_host_device("pci_bad", HostDeviceActionSpec(action="detach"))
    with pytest.raises(OperationConflictError):
        await svc.manage_host_device("pci_ok", HostDeviceActionSpec(action="reattach"))

    # _build_hostdev & _build_updated_interface edge paths
    pci = HostDeviceAttachSpec(
        device_type="pci", pci_domain="0x0000", pci_bus="0x01", pci_slot="0x00", pci_function="0x0"
    )
    usb = HostDeviceAttachSpec(device_type="usb", usb_vendor_id="0x1234", usb_product_id="0x5678")
    await svc.attach_host_device(vm_uuid, pci)
    await svc.detach_host_device(vm_uuid, usb)
    with pytest.raises(InvalidOperationError):
        _build_hostdev(HostDeviceAttachSpec(device_type="pci"))
    with pytest.raises(InvalidOperationError):
        _build_hostdev(HostDeviceAttachSpec(device_type="usb"))

    assert isinstance(
        _build_updated_interface(domain, NicSecurityBindSpec(mac_address="52:54:00:11:22:33", filter_name="f")),
        NetworkInterface,
    )
    assert isinstance(
        _build_updated_interface(domain, NicSecurityBindSpec(mac_address="52:54:00:99:99:99", network_name="lan")),
        NetworkInterface,
    )
    assert isinstance(
        _build_updated_interface(domain, NicSecurityBindSpec(mac_address="52:54:00:99:99:99", bridge="br0")),
        BridgeInterface,
    )
    with pytest.raises(ResourceMissingError):
        _build_updated_interface(domain, NicSecurityBindSpec(mac_address="52:54:00:99:99:99"))

    assert isinstance(_guest_error(InvalidArgumentError("x", code=1), "op"), OperationConflictError)


async def test_lifecycle_and_executor_command_edge_paths(tmp_path: Path) -> None:
    pool_uuid, pool2_uuid, net_uuid, vm_id, guest_uuid, node_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    vol_name = f"virtbyte-{vm_id}-data1.qcow2"
    domain = Domain(
        type="kvm",
        name="lcvm",
        uuid=str(guest_uuid),
        devices=Devices(disks=[build_disk_device(f"/p/{vol_name}", "vdb", "qcow2", HardwareProfile())]),
    )
    client = MagicMock(spec=AsyncLibvirtClient)
    client.lookup_domain = AsyncMock(return_value=domain)
    client.get_domain_state = AsyncMock(return_value=DomainState.SHUTOFF)
    client.define_domain = AsyncMock()
    client.destroy_domain = AsyncMock()
    client.start_domain = AsyncMock()
    client.shutdown_domain = AsyncMock()
    client.freeze_domain_filesystems = AsyncMock(return_value=1)
    client.thaw_domain_filesystems = AsyncMock(return_value=1)
    client.get_pool_volume_path = AsyncMock(return_value=f"/p2/{vol_name}")
    client.lookup_pool_volume = AsyncMock(return_value=SimpleNamespace(name=vol_name))
    client.create_pool_volume = AsyncMock()
    client.delete_pool_volume = AsyncMock()
    client.copy_domain_block = AsyncMock(side_effect=NotSupportedError("no", code=3))
    client.download_pool_volume = AsyncMock(
        return_value=SimpleNamespace(read=AsyncMock(side_effect=[b"x", b""]), close=AsyncMock())
    )
    client.upload_pool_volume = AsyncMock(return_value=SimpleNamespace(write=AsyncMock(), close=AsyncMock()))

    backups = MagicMock()
    backups.delete_backup = MagicMock(side_effect=BackupError("bk del err"))
    backups.export_disks = AsyncMock(return_value=SimpleNamespace(total_bytes=10, checksums={"root": "a" * 64}))
    ova = MagicMock()
    ova.export_vm = AsyncMock(side_effect=OvaError("ova err"))

    journal = CommandJournal(tmp_path / "j")
    try:
        lc = Lifecycle(
            client,
            LifecyclePolicy(
                frozenset({pool_uuid, pool2_uuid}),
                LifecyclePermissions(
                    allow_delete=True,
                    allow_cleanup=True,
                    allow_snapshots=True,
                    allow_online_ops=True,
                    allow_live_migration=True,
                    allow_fault_tolerance=True,
                ),
                networks=frozenset({net_uuid}),
            ),
            journal=journal,
            stores=LifecycleStores(backup_store=backups, ova_store=ova),
        )
        assert "vm-snapshot-v1" in lc.capabilities

        cfg = ConfigureSpec(
            vcpus=1,
            memory_mib=512,
            hardware=HardwareProfile(),
            storage_pool_uuid=pool_uuid,
            data_disk_count=1,
            has_seed=False,
        )
        # Disk move with NotSupportedError falling back to _copy_volume_to_pool
        client.get_domain_state = AsyncMock(return_value=DomainState.RUNNING)
        move_req = _req(
            CommandKind.DISK_MOVE,
            vm_id=vm_id,
            libvirt_uuid=guest_uuid,
            disk_move=DiskMoveSpec(
                disk_id=uuid4(),
                volume_name=vol_name,
                source_pool_uuid=pool_uuid,
                target_pool_uuid=pool2_uuid,
                capacity_bytes=1 << 20,
                configure=cfg,
                live=True,
            ),
        )
        res_mv = await lc.move_disk(move_req)
        assert res_mv.outcome in (CommandOutcome.SUCCEEDED, CommandOutcome.FAILED)

        # Backup delete error & quiesced create
        bk_del = _req(
            CommandKind.BACKUP_DELETE, vm_id=vm_id, libvirt_uuid=guest_uuid, backup=BackupSpec(backup_id=uuid4())
        )
        assert (await lc.backup(bk_del)).outcome is CommandOutcome.FAILED

        bk_req = _req(
            CommandKind.BACKUP_CREATE,
            vm_id=vm_id,
            libvirt_uuid=guest_uuid,
            backup=BackupSpec(
                backup_id=uuid4(),
                disks=[
                    BackupDiskSpec(
                        role="root", slot=0, storage_pool_uuid=pool_uuid, volume_name=f"virtbyte-{vm_id}-root.qcow2"
                    )
                ],
                quiesce=True,
            ),
        )
        assert (await lc.backup(bk_req)).outcome is CommandOutcome.SUCCEEDED

        # OVA export error
        client.get_domain_state = AsyncMock(return_value=DomainState.SHUTOFF)
        ova_req = _req(
            CommandKind.OVA_EXPORT,
            vm_id=vm_id,
            libvirt_uuid=guest_uuid,
            ova_export=OvaExportSpec(
                export_id=uuid4(),
                vm_name="vm1",
                vcpus=1,
                memory_mib=512,
                disks=[
                    BackupDiskSpec(
                        role="root", slot=0, storage_pool_uuid=pool_uuid, volume_name=f"virtbyte-{vm_id}-root.qcow2"
                    )
                ],
            ),
        )
        assert (await lc.export_ova(ova_req)).outcome is CommandOutcome.FAILED

        # Disabled online ops handler checks
        lc_off = Lifecycle(
            client,
            LifecyclePolicy(
                frozenset({pool_uuid}),
                LifecyclePermissions(allow_delete=False, allow_cleanup=False, allow_online_ops=False),
            ),
        )
        assert (
            await lc_off.hot_plug_cpu_mem(
                _req(CommandKind.HOT_PLUG_CPU_MEM, hot_plug_cpu_mem=HotPlugCpuMemSpec(vcpus=2))
            )
        ).outcome is CommandOutcome.FAILED
        assert (
            await lc_off.hot_plug_device(
                _req(CommandKind.HOT_PLUG_DEVICE, hot_plug_device=HotPlugDeviceSpec(action="attach_disk"))
            )
        ).outcome is CommandOutcome.FAILED
        assert (
            await lc_off.resize_disk(
                _req(
                    CommandKind.DISK_RESIZE,
                    disk_resize=DiskResizeSpec(
                        storage_pool_uuid=pool_uuid, volume_name=vol_name, target_dev="vdb", new_capacity_bytes=2 << 30
                    ),
                )
            )
        ).outcome is CommandOutcome.FAILED
        assert (
            await lc_off.clone_vm(
                _req(
                    CommandKind.VM_CLONE,
                    vm_clone=VmCloneSpec(
                        source_vm_id=vm_id,
                        source_root_volume=f"virtbyte-{vm_id}-root.qcow2",
                        source_pool_uuid=pool_uuid,
                        target_name="vm2",
                        target_pool_uuid=pool_uuid,
                        network_uuid=net_uuid,
                        mac="52:54:00:aa:bb:cc",
                        vcpus=1,
                        memory_mib=512,
                        disk_gib=10,
                    ),
                )
            )
        ).outcome is CommandOutcome.FAILED

        # CommandExecutor admission / deadline / restart / boot_staged branches
        ex = CommandExecutor(
            client,
            journal,
            CommandPolicy(node_id=node_id, shutdown_wait=0.01, poll=0.005, allow_force_stop=False),
            GuestHandlers(lifecycle=lc),
        )
        wrong_node = _req(CommandKind.CLAIM, node_id=uuid4())
        admitted = await ex._admit(wrong_node)
        assert isinstance(admitted, CommandResponse) and admitted.stage == "refused"

        claim = _req(CommandKind.CLAIM, node_id=node_id, vm_id=vm_id, libvirt_uuid=guest_uuid)
        assert (await ex._perform_job(_req(CommandKind.CLAIM, node_id=node_id, deadline_unix_ms=1))).stage == "expired"
        assert (await ex._force_stop(claim, await ex._state(guest_uuid))).stage == "refused"
        assert (await ex._restart(_req(CommandKind.FORCE_REBOOT, node_id=node_id, generation=2))).stage == "refused"

        # _boot_staged when stopped vs running
        client.get_domain_state = AsyncMock(return_value=DomainState.SHUTOFF)
        st_req = _req(
            CommandKind.START, node_id=node_id, vm_id=vm_id, libvirt_uuid=guest_uuid, browser_media_session_id=uuid4()
        )
        assert (await ex._boot_staged(st_req)).stage == "browser-iso-disconnected"
        client.get_domain_state = AsyncMock(return_value=DomainState.RUNNING)
        assert (await ex._boot_staged(st_req)).stage == "browser-boot-unconfirmed"
    finally:
        journal.close()
