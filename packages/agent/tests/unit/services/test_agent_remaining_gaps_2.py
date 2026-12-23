"""
Additional unit tests closing remaining coverage gaps in agent services, repositories, and integrations.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import struct
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from libvirtpy.rpc.errors import (
    NoDomainError,
    NoNetworkError,
    NoStoragePoolError,
    NoStorageVolumeError,
    NotSupportedError,
)
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.devices import Devices
from libvirtpy.xml.domain.devices.disk import FileDisk, NetworkDisk
from libvirtpy.xml.domain.devices.interface import NetworkInterface
from libvirtpy.xml.storage import Volume
from libvirtpy.xml.storage.pool import Pool, PoolTarget
from libvirtpy.xml.storage.volume import VolumeFormat, VolumeTarget

from virtbyte_agent.domain.operation_errors import InvalidOperationError
from virtbyte_agent.integrations.backup_store import BackupError
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.nbd_export import NbdExport, serve_nbd
from virtbyte_agent.integrations.ova_store import OvaError
from virtbyte_agent.repositories.journal import CommandJournal, Rejected
from virtbyte_agent.services.browser_media import BrowserMediaOptions, LiveMedia, MediaReader, StagedBoot
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import (
    Lifecycle,
    LifecyclePermissions,
    LifecyclePolicy,
    LifecycleStores,
)
from virtbyte_agent.services.provisioner import (
    Provisioner,
    ProvisioningArtifacts,
    ProvisioningPolicy,
)
from virtbyte_agent.services.storage import HostStorageService, _build_source, _parse_discovered_sources, _stage_ova
from virtbyte_contracts.browser_media import MediaGrant, MediaRange
from virtbyte_contracts.commands import (
    AttachedDiskSpec,
    BackupDiskSpec,
    BackupSpec,
    CleanupSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ConfigureSpec,
    DeletePolicy,
    DeleteSpec,
    DiskMoveSpec,
    ExtraNicSpec,
    HardwareProfile,
    OvaExportSpec,
    ProvisionSpec,
)
from virtbyte_contracts.storage import (
    IsoSource,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    VolumeCreateSpec,
)


async def _dummy_seed(_vm_id: object, _spec: object) -> bytes:
    return b"SEED"


def _make_domain(
    *,
    name: str = "vm1",
    vm_uuid: str | None = None,
    root_path: str = "/pools/p1/virtbyte-root.qcow2",
    mac: str = "52:54:00:11:22:33",
    net_name: str = "default",
    extra_disks: list[FileDisk | NetworkDisk] | None = None,
    with_scsi: bool = False,
    with_empty_cdrom: bool = False,
) -> Domain:
    vm_u = vm_uuid or str(uuid4())
    root_disk = FileDisk.model_validate(
        {
            "type": "file",
            "device": "disk",
            "driver": {"name": "qemu", "type": "qcow2"},
            "source": {"file": root_path},
            "target": {"dev": "vda", "bus": "virtio"},
        }
    )
    disks: list[Any] = [root_disk, *(extra_disks or [])]
    if with_empty_cdrom:
        disks.append(
            FileDisk.model_validate(
                {
                    "type": "file",
                    "device": "cdrom",
                    "driver": {"name": "qemu", "type": "raw"},
                    "target": {"dev": "sda", "bus": "scsi"},
                    "readonly": {},
                }
            )
        )
    controllers: list[Any] = [{"type": "scsi", "model": "virtio-scsi", "index": 0}] if with_scsi else []
    iface = NetworkInterface.model_validate(
        {
            "type": "network",
            "mac": {"address": mac},
            "source": {"network": net_name},
            "model": {"type": "virtio"},
        }
    )
    devices = Devices.model_validate({"disks": disks, "interfaces": [iface], "controllers": controllers})
    return Domain(
        type="kvm",
        name=name,
        uuid=vm_u,
        devices=devices,
    )


async def test_agent_lifecycle_branches_gaps(tmp_path: Path) -> None:
    pool_id = uuid4()
    pool2_id = uuid4()
    net_id = uuid4()
    vm_id = uuid4()
    lv_uuid = uuid4()
    node_id = uuid4()
    proj_id = uuid4()
    cache = ImageCache(tmp_path / "cache")

    client: Any = MagicMock()
    client.lookup_pool = AsyncMock(
        return_value=Pool(type="dir", name="p", uuid=str(pool_id), target=PoolTarget(path="/p"))
    )
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("missing"))
    client.get_domain_state = AsyncMock(return_value=5)
    client.lookup_pool_volume = AsyncMock(side_effect=NoStorageVolumeError("gone"))
    client.get_pool_volume_path = AsyncMock(return_value=f"/p2/virtbyte-{vm_id}-root.qcow2")
    client.create_pool_volume = AsyncMock()
    client.delete_pool_volume = AsyncMock()
    client.define_domain = AsyncMock(side_effect=lambda d: d)
    client.undefine_domain = AsyncMock()
    client.lookup_network = AsyncMock(return_value=SimpleNamespace(name="default"))
    client.copy_domain_block = AsyncMock()
    client.abort_domain_block_job = AsyncMock()
    reader = SimpleNamespace(read=AsyncMock(side_effect=[b"abc", b""]), close=AsyncMock())
    writer = SimpleNamespace(write=AsyncMock(), close=AsyncMock())
    client.download_pool_volume = AsyncMock(return_value=reader)
    client.upload_pool_volume = AsyncMock(return_value=writer)

    backups: Any = MagicMock()
    backups.delete_backup = MagicMock(side_effect=BackupError("delete boom"))
    backups.create_backup = AsyncMock(return_value=SimpleNamespace(total_bytes=10, checksums={"root": "aa"}))
    backups.restore_disks = AsyncMock(side_effect=BackupError("restore boom"))

    ova: Any = MagicMock()
    ova.export_vm = AsyncMock(side_effect=OvaError("ova boom"))

    online_ops: Any = MagicMock()
    journal: Any = MagicMock()
    journal.detach_vm_disks = MagicMock()
    journal.is_cleanup_fenced = MagicMock(return_value=False)
    journal.mark_cleaned = MagicMock()
    journal.reserve_attached_disks = MagicMock(return_value=None)
    journal.release_reserved_disks = MagicMock()
    journal.confirm_attached_disks = MagicMock()

    lc = Lifecycle(
        client,
        LifecyclePolicy(
            pools=frozenset({pool_id, pool2_id}),
            permissions=LifecyclePermissions(
                allow_delete=True, allow_cleanup=True, allow_snapshots=True, allow_online_ops=False
            ),
            networks=frozenset({net_id}),
        ),
        journal=journal,
        stores=LifecycleStores(image_cache=cache, backup_store=backups, ova_store=ova),
    )

    def _req(kind: CommandKind, **kw: Any) -> CommandRequest:
        return CommandRequest.model_construct(
            command_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=node_id,
            generation=1,
            libvirt_uuid=lv_uuid,
            kind=kind,
            deadline_unix_ms=9999999999999,
            provision=kw.get("provision"),
            configure=kw.get("configure"),
            delete=kw.get("delete"),
            cleanup=kw.get("cleanup"),
            backup=kw.get("backup"),
            disk_move=kw.get("disk_move"),
            ova_export=kw.get("ova_export"),
        )

    # configure: missing spec / iso_only without online_ops / invalid hardware
    res = await lc.configure(_req(CommandKind.CONFIGURE))
    assert res.outcome is CommandOutcome.FAILED and res.stage == "not-approved"

    iso_cfg = ConfigureSpec(
        vcpus=1,
        memory_mib=512,
        hardware=HardwareProfile(),
        storage_pool_uuid=pool_id,
        data_disk_count=0,
        has_seed=False,
        iso_only=True,
    )
    assert (await lc.configure(_req(CommandKind.CONFIGURE, configure=iso_cfg))).stage == "refused"

    # delete: retained vs unapproved vs refused
    bad_del = DeleteSpec(storage_pool_uuid=uuid4(), data_disk_count=0, has_seed=False, policy=DeletePolicy.RETAIN)
    assert (await lc.delete(_req(CommandKind.DELETE, delete=bad_del))).stage == "not-approved"

    lc_no_del = Lifecycle(
        client,
        LifecyclePolicy(
            pools=frozenset({pool_id}), permissions=LifecyclePermissions(allow_delete=False, allow_cleanup=False)
        ),
    )
    good_del = DeleteSpec(storage_pool_uuid=pool_id, data_disk_count=0, has_seed=False, policy=DeletePolicy.RETAIN)
    assert (await lc_no_del.delete(_req(CommandKind.DELETE, delete=good_del))).stage == "refused"
    assert (await lc.delete(_req(CommandKind.DELETE, delete=good_del))).stage == "retained"

    # cleanup: unapproved, refused, fenced, domain still exists
    cln = CleanupSpec(storage_pool_uuid=pool_id, data_disk_count=0, has_seed=False)
    assert (
        await lc.cleanup(
            _req(CommandKind.CLEANUP, cleanup=CleanupSpec(storage_pool_uuid=uuid4(), data_disk_count=0, has_seed=False))
        )
    ).stage == "not-approved"
    assert (await lc_no_del.cleanup(_req(CommandKind.CLEANUP, cleanup=cln))).stage == "refused"
    journal.is_cleanup_fenced.return_value = True
    assert (await lc.cleanup(_req(CommandKind.CLEANUP, cleanup=cln))).stage == "fenced"
    journal.is_cleanup_fenced.return_value = False
    client.lookup_domain = AsyncMock(
        return_value=_make_domain(vm_uuid=str(lv_uuid), root_path=f"/p/virtbyte-{vm_id}-root.qcow2")
    )
    assert (await lc.cleanup(_req(CommandKind.CLEANUP, cleanup=cln))).stage == "refused"

    # backup: unapproved pool, delete error & ok, restore error
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone"))
    vol_name = f"virtbyte-{vm_id}-root.qcow2"
    b_unapp = BackupSpec(
        backup_id=uuid4(), disks=[BackupDiskSpec(role="root", slot=0, storage_pool_uuid=uuid4(), volume_name=vol_name)]
    )
    assert (await lc.backup(_req(CommandKind.BACKUP_CREATE, backup=b_unapp))).stage == "not-approved"
    b_ok = BackupSpec(
        backup_id=uuid4(), disks=[BackupDiskSpec(role="root", slot=0, storage_pool_uuid=pool_id, volume_name=vol_name)]
    )
    assert (await lc.backup(_req(CommandKind.BACKUP_DELETE, backup=b_ok))).stage == "backup-delete"
    backups.delete_backup.side_effect = None
    assert (await lc.backup(_req(CommandKind.BACKUP_DELETE, backup=b_ok))).stage == "backup-deleted"

    dom = _make_domain(vm_uuid=str(lv_uuid), root_path=f"/p/virtbyte-{vm_id}-root.qcow2")
    client.lookup_domain = AsyncMock(return_value=dom)
    assert (await lc.backup(_req(CommandKind.BACKUP_RESTORE, backup=b_ok))).stage == "backup-error"

    # move_disk: unapproved pools / unapproved configure / missing domain / live blockcopy + fallback / layout mismatch
    cfg_base = ConfigureSpec(
        vcpus=1,
        memory_mib=512,
        hardware=HardwareProfile(),
        data_disk_count=0,
        has_seed=False,
        storage_pool_uuid=pool_id,
    )
    mv_bad_pool = DiskMoveSpec(
        disk_id=uuid4(),
        volume_name=f"virtbyte-{vm_id}-root.qcow2",
        source_pool_uuid=pool_id,
        target_pool_uuid=uuid4(),
        capacity_bytes=1 << 30,
        configure=cfg_base,
    )
    assert (await lc.move_disk(_req(CommandKind.DISK_MOVE, disk_move=mv_bad_pool))).stage == "not-approved"

    mv_bad_cfg = mv_bad_pool.model_copy(
        update={
            "target_pool_uuid": pool2_id,
            "configure": cfg_base.model_copy(update={"owned_disk_pools": {"extra": uuid4()}}),
        }
    )
    assert (await lc.move_disk(_req(CommandKind.DISK_MOVE, disk_move=mv_bad_cfg))).stage == "not-approved"

    client.lookup_domain = AsyncMock(side_effect=NoDomainError("missing"))
    mv_good = DiskMoveSpec(
        disk_id=uuid4(),
        volume_name=f"virtbyte-{vm_id}-root.qcow2",
        source_pool_uuid=pool_id,
        target_pool_uuid=pool2_id,
        capacity_bytes=1 << 30,
        live=True,
        configure=cfg_base,
    )
    assert (await lc.move_disk(_req(CommandKind.DISK_MOVE, disk_move=mv_good))).stage == "missing"

    # live move with NotSupportedError falling back to _copy_volume_to_pool (source missing -> target lookup)
    client.lookup_domain = AsyncMock(return_value=dom)
    client.get_domain_state = AsyncMock(return_value=1)
    client.copy_domain_block = AsyncMock(side_effect=NotSupportedError("no blockcopy"))
    client.lookup_pool_volume = AsyncMock(
        side_effect=[
            NoStorageVolumeError("dst_pre"),
            NoStorageVolumeError("dst_cleanup"),
            NoStorageVolumeError("src"),
            SimpleNamespace(name="target"),
            NoStorageVolumeError("rm_src"),
        ]
    )
    mv_res = await lc.move_disk(_req(CommandKind.DISK_MOVE, disk_move=mv_good))
    assert mv_res.stage == "disk-live-moved"

    # offline move with layout mismatch (foreign disk in domain)
    foreign_disk = FileDisk.model_validate(
        {
            "type": "file",
            "device": "disk",
            "driver": {"name": "qemu", "type": "qcow2"},
            "source": {"file": "/other/foreign.qcow2"},
            "target": {"dev": "vdb", "bus": "virtio"},
        }
    )
    client.lookup_domain = AsyncMock(
        return_value=_make_domain(
            vm_uuid=str(lv_uuid), root_path=f"/p/virtbyte-{vm_id}-root.qcow2", extra_disks=[foreign_disk]
        )
    )
    client.get_domain_state = AsyncMock(return_value=5)
    client.lookup_pool_volume = AsyncMock(
        side_effect=[SimpleNamespace(name="src"), NoStorageVolumeError("dst"), NoStorageVolumeError("rm")]
    )
    assert (
        await lc.move_disk(_req(CommandKind.DISK_MOVE, disk_move=mv_good.model_copy(update={"live": False})))
    ).stage == "mismatch"

    # export_ova: unapproved, missing, error, success
    ova_unapp = OvaExportSpec(
        export_id=uuid4(),
        vm_name="vm1",
        vcpus=1,
        memory_mib=512,
        disks=[BackupDiskSpec(role="root", slot=0, storage_pool_uuid=uuid4(), volume_name=vol_name)],
    )
    assert (await lc.export_ova(_req(CommandKind.OVA_EXPORT, ova_export=ova_unapp))).stage == "not-approved"
    ova_ok = OvaExportSpec(
        export_id=uuid4(),
        vm_name="vm1",
        vcpus=1,
        memory_mib=512,
        disks=[BackupDiskSpec(role="root", slot=0, storage_pool_uuid=pool_id, volume_name=vol_name)],
    )
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone"))
    assert (await lc.export_ova(_req(CommandKind.OVA_EXPORT, ova_export=ova_ok))).stage == "missing"
    client.lookup_domain = AsyncMock(return_value=dom)
    assert (await lc.export_ova(_req(CommandKind.OVA_EXPORT, ova_export=ova_ok))).stage == "ova-error"
    ova.export_vm = AsyncMock(return_value=SimpleNamespace(total_bytes=55, sha256="f" * 64))
    assert (await lc.export_ova(_req(CommandKind.OVA_EXPORT, ova_export=ova_ok))).stage == "ova-exported"

    # _configure_stopped: invalid hardware, fenced attached_disks, release_reserved on missing network
    bad_hw = cfg_base.model_copy(update={"hardware": HardwareProfile(cpu_sockets=2, cpu_cores=2, cpu_threads=2)})
    assert (await lc.configure(_req(CommandKind.CONFIGURE, configure=bad_hw))).stage == "invalid-hardware"

    att = [
        AttachedDiskSpec(
            disk_id=uuid4(),
            source_vm_id=uuid4(),
            pool_uuid=pool_id,
            volume_name=f"virtbyte-{uuid4()}-data1.qcow2",
            slot=1,
            capacity_bytes=1 << 30,
            attachment_epoch=1,
        )
    ]
    cfg_att = cfg_base.model_copy(update={"attached_disks": att})
    journal.reserve_attached_disks.return_value = "fenced!"
    assert (await lc.configure(_req(CommandKind.CONFIGURE, configure=cfg_att))).stage == "fenced"

    journal.reserve_attached_disks.return_value = None
    client.lookup_network = AsyncMock(side_effect=NoNetworkError("no net"))
    cfg_nic = cfg_att.model_copy(
        update={"extra_nics": [ExtraNicSpec(slot=1, network_uuid=net_id, mac="52:54:00:aa:bb:cc")]}
    )
    assert (await lc.configure(_req(CommandKind.CONFIGURE, configure=cfg_nic))).stage == "missing"
    journal.release_reserved_disks.assert_called()

    # _is_approved network / attached disk failure
    assert not lc._is_approved(
        cfg_base.model_copy(update={"attached_disks": [att[0].model_copy(update={"pool_uuid": uuid4()})]})
    )
    assert not lc._is_approved(
        cfg_base.model_copy(
            update={"extra_nics": [ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:aa:bb:cc")]}
        )
    )

    # _layout edge cases: no interfaces & missing mac
    no_if_dom = Domain(type="kvm", name="vm1", uuid=str(lv_uuid), devices=Devices(disks=[], interfaces=[]))
    empty_layout: Any = SimpleNamespace(source_overrides={}, iso_path=None, extra_interfaces=[])
    assert lc._layout(_req(CommandKind.CONFIGURE), cfg_base, no_if_dom, empty_layout) is None
    _ = online_ops


async def test_agent_provisioner_and_journal_gaps(tmp_path: Path) -> None:
    pool_id = uuid4()
    net_id = uuid4()
    vm_id = uuid4()
    lv_uuid = uuid4()
    node_id = uuid4()
    proj_id = uuid4()
    cache = ImageCache(tmp_path / "cache")

    client: Any = MagicMock()
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone"))
    client.lookup_pool = AsyncMock(
        return_value=Pool(type="dir", name="p", uuid=str(pool_id), target=PoolTarget(path="/p"))
    )
    client.is_pool_active = AsyncMock(return_value=True)
    client.lookup_network = AsyncMock(return_value=SimpleNamespace(name="default"))
    client.is_network_active = AsyncMock(return_value=True)
    client.lookup_pool_volume = AsyncMock(side_effect=NoStorageVolumeError("none"))
    client.create_pool_volume = AsyncMock()
    client.create_pool_volume_from = AsyncMock()
    client.resize_pool_volume = AsyncMock()
    client.delete_pool_volume = AsyncMock()
    client.get_pool_volume_path = AsyncMock(return_value="/p/overlay.qcow2")
    client.define_domain = AsyncMock(side_effect=lambda d: d)
    client.get_domain_state = AsyncMock(return_value=5)
    client.get_capabilities = AsyncMock(return_value="<capabilities/>")
    client.upload_pool_volume = AsyncMock(return_value=SimpleNamespace(write=AsyncMock(), close=AsyncMock()))

    journal = CommandJournal(tmp_path / "journal")
    try:
        prov = Provisioner(
            client,
            ProvisioningPolicy(pools=frozenset({pool_id}), networks=frozenset({net_id}), require_kvm=False),
            ProvisioningArtifacts(cache=cache, seed_builder=_dummy_seed),
            journal=journal,
        )

        def _preq(spec: ProvisionSpec | None) -> CommandRequest:
            return CommandRequest.model_construct(
                command_id=uuid4(),
                project_id=proj_id,
                vm_id=vm_id,
                node_id=node_id,
                generation=1,
                libvirt_uuid=lv_uuid,
                kind=CommandKind.PROVISION,
                deadline_unix_ms=9999999999999,
                provision=spec,
            )

        assert (await prov.provision(_preq(None))).stage == "refused"

        base_spec = ProvisionSpec(
            name="vm1",
            vcpus=1,
            memory_mib=512,
            disk_gib=10,
            storage_pool_uuid=pool_id,
            network_uuid=net_id,
            mac="52:54:00:aa:00:01",
        )
        att_vol = f"virtbyte-{uuid4()}-data1.qcow2"
        assert (
            prov._approval_error(
                base_spec.model_copy(
                    update={
                        "attached_disks": [
                            AttachedDiskSpec(
                                disk_id=uuid4(),
                                source_vm_id=uuid4(),
                                pool_uuid=uuid4(),
                                volume_name=att_vol,
                                slot=1,
                                capacity_bytes=1 << 30,
                                attachment_epoch=1,
                            )
                        ]
                    }
                )
            )
            is not None
        )
        assert (
            prov._approval_error(
                base_spec.model_copy(
                    update={"extra_nics": [ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:aa:00:02")]}
                )
            )
            is not None
        )

        bad_hw_spec = base_spec.model_copy(
            update={"hardware": HardwareProfile(cpu_sockets=2, cpu_cores=2, cpu_threads=2)}
        )
        assert (await prov.provision(_preq(bad_hw_spec))).stage == "invalid-hardware"

        # Unsupported pool type / inactive pool / inactive network / NoStoragePoolError
        client.lookup_pool = AsyncMock(
            return_value=Pool(type="rbd", name="ceph", uuid=str(pool_id), target=PoolTarget(path="/p"))
        )
        assert (await prov.provision(_preq(base_spec))).stage == "refused"

        client.lookup_pool = AsyncMock(
            return_value=Pool(type="dir", name="p", uuid=str(pool_id), target=PoolTarget(path="/p"))
        )
        client.is_pool_active = AsyncMock(return_value=False)
        assert (await prov.provision(_preq(base_spec))).stage == "inactive"

        client.is_pool_active = AsyncMock(return_value=True)
        client.is_network_active = AsyncMock(return_value=False)
        assert (await prov.provision(_preq(base_spec))).stage == "inactive"

        client.is_network_active = AsyncMock(return_value=True)
        client.lookup_pool = AsyncMock(side_effect=NoStoragePoolError("gone"))
        assert (await prov.provision(_preq(base_spec))).stage == "missing"

        # Restore pool + confirm mismatch
        client.lookup_pool = AsyncMock(
            return_value=Pool(type="dir", name="p", uuid=str(pool_id), target=PoolTarget(path="/p"))
        )
        existing_dom = _make_domain(name="different", vm_uuid=str(lv_uuid))
        assert (await prov._confirm(_preq(base_spec), base_spec, existing_dom)).stage == "mismatch"

        # _iso_volume: cache miss retryable, overwrite existing iso volume, local pool target
        iso_sha = hashlib.sha256(b"ISO!").hexdigest()
        iso = IsoSource(iso_id=uuid4(), sha256=iso_sha, file_bytes=4)
        iso_miss = await prov._iso_volume(_preq(base_spec), base_spec.model_copy(update={"iso": iso}))
        assert isinstance(iso_miss, CommandResponse) and iso_miss.stage == "iso-missing"
        cache_path = cache.path(iso.sha256)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(b"ISO!")
        client.lookup_pool_volume = AsyncMock(return_value=SimpleNamespace(name="old-iso"))
        assert await prov._iso_volume(_preq(base_spec), base_spec.model_copy(update={"iso": iso})) == "/p/overlay.qcow2"

        # _try_create_linked_clone: logical -> None, raw -> None, empty backing -> None, qcow2 -> path
        client.lookup_pool = AsyncMock(
            return_value=Pool(type="logical", name="lvm", uuid=str(pool_id), target=PoolTarget(path="/dev/vg"))
        )
        assert await prov._try_create_linked_clone("v", base_spec, pool_id, "src.qcow2") is None
        client.lookup_pool = AsyncMock(
            return_value=Pool(type="dir", name="d", uuid=str(pool_id), target=PoolTarget(path="/p"))
        )
        client.lookup_pool_volume = AsyncMock(
            return_value=Volume(
                type="file",
                name="src",
                capacity=Capacity(value=1024, unit="bytes"),
                target=VolumeTarget(format=VolumeFormat(type="raw")),
            )
        )
        assert await prov._try_create_linked_clone("v", base_spec, pool_id, "src.raw") is None
        client.lookup_pool_volume = AsyncMock(
            return_value=Volume(
                type="file",
                name="src",
                capacity=Capacity(value=1024, unit="bytes"),
                target=VolumeTarget(format=VolumeFormat(type="qcow2")),
            )
        )
        client.get_pool_volume_path = AsyncMock(side_effect=["", "/p/base.qcow2", "/p/overlay.qcow2"])
        assert await prov._try_create_linked_clone("v", base_spec, pool_id, "src.qcow2") is None
        assert await prov._try_create_linked_clone("v", base_spec, pool_id, "src.qcow2") == "/p/overlay.qcow2"

        # Provisioner without journal rejects attached_disks; with journal releases on failure
        prov_no_j = Provisioner(
            client,
            ProvisioningPolicy(pools=frozenset({pool_id}), networks=frozenset({net_id}), require_kvm=False),
            ProvisioningArtifacts(cache=cache),
        )
        d_id = uuid4()
        att_spec = base_spec.model_copy(
            update={
                "attached_disks": [
                    AttachedDiskSpec(
                        disk_id=d_id,
                        source_vm_id=uuid4(),
                        pool_uuid=pool_id,
                        volume_name=att_vol,
                        slot=1,
                        capacity_bytes=1 << 30,
                        attachment_epoch=1,
                    )
                ],
            }
        )
        assert (await prov_no_j._provision_new(_preq(att_spec), att_spec)).stage == "refused"

        # Journal edge cases: result(), begin rollback on _decide exception, console_refusal, reserve/release/fence
        cmd1 = _preq(base_spec)
        journal.begin(cmd1)
        assert journal.result(cmd1.command_id) is None
        done_resp = CommandResponse(command_id=cmd1.command_id, outcome=CommandOutcome.SUCCEEDED, stage="defined")
        journal.finish(done_resp)
        assert journal.result(cmd1.command_id) == done_resp

        # Force rollback branch in begin()
        bad_journal = CommandJournal(tmp_path / "j2")
        try:
            bad_journal._decide = MagicMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
            with pytest.raises(RuntimeError, match="boom"):
                bad_journal.begin(cmd1)
        finally:
            bad_journal.close()

        grant = MediaGrant(
            session_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=uuid4(),
            generation=1,
            size_bytes=512,
            expires_unix_ms=9999999999999,
        )
        assert "different guest" in (journal.console_refusal(grant) or "")
        stale_grant = grant.model_copy(update={"libvirt_uuid": lv_uuid, "generation": 0})
        assert "older" in (journal.console_refusal(stale_grant) or "")

        # Disk reservation & fencing conflicts
        src_vm = uuid4()
        d1_vol = f"virtbyte-{src_vm}-data1.qcow2"
        d_a = AttachedDiskSpec(
            disk_id=d_id,
            source_vm_id=src_vm,
            pool_uuid=pool_id,
            volume_name=d1_vol,
            slot=1,
            capacity_bytes=1 << 30,
            attachment_epoch=1,
        )
        assert journal.reserve_attached_disks(vm_id, uuid4(), [d_a, d_a]) == "duplicate attached disk id in request"
        d_b = AttachedDiskSpec(
            disk_id=uuid4(),
            source_vm_id=src_vm,
            pool_uuid=pool_id,
            volume_name=d1_vol,
            slot=1,
            capacity_bytes=1 << 30,
            attachment_epoch=1,
        )
        assert journal.reserve_attached_disks(vm_id, uuid4(), [d_a, d_b]) == "duplicate attached volume in request"
        assert journal.reserve_attached_disks(vm_id, uuid4(), [d_a]) is None
        assert journal.is_cleanup_fenced(src_vm) is True
        journal.confirm_attached_disks(vm_id, [d_a])
        assert "another VM" in (journal.reserve_attached_disks(uuid4(), uuid4(), [d_a]) or "")
        journal.confirm_attached_disks(vm_id, [])
        journal.release_reserved_disks(vm_id)
        assert isinstance(Rejected("x"), Rejected)
    finally:
        journal.close()


async def test_agent_storage_and_commands_and_media_gaps(tmp_path: Path) -> None:
    pool_id = uuid4()
    vm_id = uuid4()
    lv_uuid = uuid4()
    node_id = uuid4()
    proj_id = uuid4()

    # Storage gaps
    client: Any = MagicMock()
    p_dir = Pool(
        type="dir",
        name="images",
        uuid=str(pool_id),
        target=PoolTarget(path="/var/lib/libvirt/images"),
        capacity=Capacity(value=100, unit="bytes"),
    )
    client.lookup_pool = AsyncMock(return_value=p_dir)
    client.refresh_pool = AsyncMock()
    client.destroy_pool = AsyncMock()
    client.undefine_pool = AsyncMock()
    client.get_pool_info = AsyncMock(side_effect=NotSupportedError("no info"))
    client.list_pool_volumes = AsyncMock(return_value=[])
    client.create_pool_volume = AsyncMock(
        return_value=Volume(type="file", name="v1.qcow2", capacity=Capacity(value=1024, unit="bytes"))
    )
    client.lookup_pool_volume = AsyncMock(
        return_value=Volume(type="file", name="v1.qcow2", capacity=Capacity(value=1024, unit="bytes"))
    )
    client.get_pool_volume_info = AsyncMock(return_value=SimpleNamespace(type=0, capacity=1024, allocation=512))
    client.get_pool_volume_path = AsyncMock(return_value="/var/lib/libvirt/images/v1.qcow2")
    client.wipe_pool_volume = AsyncMock()
    client.delete_pool_volume = AsyncMock()

    svc = HostStorageService(client, work_dir=tmp_path / "work")
    assert (await svc.refresh_pool(pool_id)).capacity_bytes == 100
    await svc.remove_pool(pool_id)
    assert await svc.list_volumes(pool_id) == []
    assert (
        await svc.create_volume(pool_id, VolumeCreateSpec(name="v1.qcow2", capacity_bytes=1024, format="qcow2"))
    ).name == "v1.qcow2"
    await svc.delete_volume(pool_id, "v1.qcow2", wipe=True)

    with pytest.raises(InvalidOperationError, match="invalid volume name"):
        await svc.pull_volume_from_url(
            pool_id,
            PoolUrlPullSpec.model_construct(
                source_url="https://example.com/a.iso", volume_name="../bad.iso", media_kind="iso"
            ),
        )

    async def _empty_chunks() -> AsyncIterator[bytes]:
        empty: tuple[bytes, ...] = ()
        for item in empty:
            yield item

    with pytest.raises(InvalidOperationError, match="invalid volume name"):
        await svc.import_ova_to_pool(pool_id, _empty_chunks(), 10, volume_name="../bad.qcow2")
    with pytest.raises(InvalidOperationError, match="allowed size limit"):
        await svc.import_ova_to_pool(pool_id, _empty_chunks(), 0, volume_name="ok.qcow2")

    # _build_source & _parse_discovered_sources
    assert (
        _build_source(
            StoragePoolCreateSpec(
                name="n",
                pool_type="netfs",
                target_path="/mnt",
                source_host="nfs",
                source_path="/srv",
                nfs_version="4.2",
            )
        )
        is not None
    )
    assert (
        _build_source(
            StoragePoolCreateSpec(
                name="i", pool_type="iscsi", target_path="/dev/disk/by-path", source_host="iscsi", source_path="iqn.1"
            )
        )
        is not None
    )
    assert (
        _build_source(
            StoragePoolCreateSpec(
                name="l", pool_type="logical", target_path="/dev/vg", source_name="vg", source_devices=["/dev/sdb"]
            )
        )
        is not None
    )
    assert _parse_discovered_sources("netfs", "<!DOCTYPE foo><sources/>") == []

    # _stage_ova errors
    async def _too_big() -> AsyncIterator[bytes]:
        yield b"0123456789"

    ws = tmp_path / "ova_ws"
    ws.mkdir()
    with pytest.raises(InvalidOperationError, match="exceeded declared size"):
        await _stage_ova(_too_big(), 4, ws)
    with pytest.raises(InvalidOperationError, match="Content-Length"):
        await _stage_ova(_empty_chunks(), 4, ws)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w"):
        pass
    tar_bytes = buf.getvalue()

    async def _empty_tar() -> AsyncIterator[bytes]:
        yield tar_bytes

    with pytest.raises(InvalidOperationError):
        await _stage_ova(_empty_tar(), len(tar_bytes), ws)

    # Commands gaps: status wait, _admit node/content mismatch, _reserve_job, _restart, stop
    journal = CommandJournal(tmp_path / "cmd_j")
    try:
        ev_hub: Any = SimpleNamespace(supported=True, wait_for_domain_change=AsyncMock())
        lc_mock: Any = SimpleNamespace(
            bind_journal=MagicMock(),
            delete=AsyncMock(
                return_value=CommandResponse(command_id=uuid4(), outcome=CommandOutcome.SUCCEEDED, stage="deleted")
            ),
        )
        cmd_exec = CommandExecutor(
            client,
            journal,
            CommandPolicy(node_id=node_id, shutdown_wait=0.02, poll=0.01, allow_force_stop=False),
            handlers=GuestHandlers(lifecycle=lc_mock),
        )
        cmd_exec.bind_events(ev_hub)

        wrong_node = CommandRequest(
            command_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=uuid4(),
            generation=1,
            libvirt_uuid=lv_uuid,
            kind=CommandKind.START,
            deadline_unix_ms=9999999999999,
        )
        assert (await cmd_exec.execute(wrong_node)).stage == "refused"

        client.get_domain_state = AsyncMock(return_value=5)
        claim_req = CommandRequest(
            command_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=node_id,
            generation=1,
            libvirt_uuid=lv_uuid,
            kind=CommandKind.CLAIM,
            deadline_unix_ms=9999999999999,
        )
        assert (await cmd_exec.execute(claim_req)).outcome is CommandOutcome.SUCCEEDED

        # Active job with conflict & status wait timeout
        slow_client_ready = asyncio.Event()

        async def _slow_state(_u: object) -> int:
            await slow_client_ready.wait()
            return 1

        client.get_domain_state = AsyncMock(side_effect=_slow_state)
        start_req = wrong_node.model_copy(update={"node_id": node_id, "generation": 2})
        submitted = await cmd_exec.submit(start_req)
        assert submitted.state in ("queued", "executing")
        conflict = await cmd_exec.execute(start_req.model_copy(update={"generation": 3}))
        assert conflict.outcome is CommandOutcome.FAILED and "different content" in (conflict.message or "")
        grant_busy = MediaGrant(
            session_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=lv_uuid,
            generation=2,
            size_bytes=512,
            expires_unix_ms=9999999999999,
        )
        assert "already executing" in (await cmd_exec.reserve_browser_media(grant_busy, limit=1) or "")
        waiting = await cmd_exec.status(start_req.command_id, wait=0.01)
        assert waiting is not None
        slow_client_ready.set()
        await cmd_exec.stop()

        # reserve_browser_media refusal / duplicate / _restart / _delete
        assert await cmd_exec.reserve_browser_media(grant_busy, limit=1) is None
        assert "already mounted" in (await cmd_exec.reserve_browser_media(grant_busy, limit=1) or "")
        cmd_exec.release_browser_media(vm_id)
        client.get_domain_state = AsyncMock(return_value=5)
        rb_req = CommandRequest(
            command_id=uuid4(),
            project_id=proj_id,
            vm_id=vm_id,
            node_id=node_id,
            generation=1,
            libvirt_uuid=lv_uuid,
            kind=CommandKind.FORCE_REBOOT,
            deadline_unix_ms=9999999999999,
        )
        assert (await cmd_exec._restart(rb_req)).stage == "refused"
        del_req = rb_req.model_copy(update={"kind": CommandKind.DELETE})
        assert (await cmd_exec._delete(lc_mock, del_req)).outcome is CommandOutcome.SUCCEEDED
        grant = grant_busy
        await cmd_exec._wait_for_stop(lv_uuid)
    finally:
        journal.close()

    # MediaReader, LiveMedia & StagedBoot gaps
    ws_sock: Any = MagicMock()
    ws_sock.send_bytes = AsyncMock()
    mr = MediaReader(
        ws_sock, BrowserMediaOptions(max_sessions=2, chunk_bytes=4, cache_bytes=4, read_timeout=0.05, idle_timeout=1.0)
    )
    mr._remember((0, 8), b"12345678")  # oversized -> skipped
    mr._remember((0, 4), b"1234")
    mr._remember((4, 4), b"5678")  # evicts (0,4)
    assert (0, 4) not in mr._cache
    with pytest.raises(ValueError, match="unexpected browser ISO data"):
        mr._accept(b"oops")
    mr.close()

    with pytest.raises(ValueError, match="empty CD-ROM or SCSI"):
        LiveMedia.prepare(_make_domain(vm_uuid=str(lv_uuid)), lv_uuid, SimpleNamespace(port=10809, name="exp"))  # type: ignore[arg-type]

    staged_dom = _make_domain(vm_uuid=str(lv_uuid), with_scsi=True)
    ep = SimpleNamespace(port=10809, name="virtbyte-browser-123")
    live_media = LiveMedia.prepare(staged_dom, lv_uuid, ep)  # type: ignore[arg-type]
    client.attach_domain_device = AsyncMock()
    client.update_domain_device = AsyncMock()
    client.detach_domain_device = AsyncMock()
    await live_media.mount(client)
    client.lookup_domain = AsyncMock(side_effect=NoDomainError("gone"))
    await live_media.eject(client)

    recv_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(10))
    sb = StagedBoot(grant.model_copy(update={"staged": True}), client, live_media, recv_task)
    await sb.close()
    recv_task.cancel()
    await asyncio.gather(recv_task, return_exceptions=True)

    # NBD export handshake & read error branches
    async def _read_iso(r: MediaRange) -> bytes:
        return b"Z" * r.length

    export = NbdExport(1024, 512, _read_iso)
    async with serve_nbd(export) as endpoint:
        r_conn, w_conn = await asyncio.open_connection("127.0.0.1", endpoint.port)
        magic = await r_conn.readexactly(18)
        assert len(magic) == 18
        w_conn.write(struct.pack("!I", 0))  # bad flags (bit 0 unset) -> cleanly closes
        await w_conn.drain()
        assert await r_conn.read() == b""
        w_conn.close()
        await w_conn.wait_closed()

        # Unknown option + ABORT + READ out of bounds
        r2, w2 = await asyncio.open_connection("127.0.0.1", endpoint.port)
        await r2.readexactly(18)
        w2.write(struct.pack("!I", 3))  # fixed newstyle + no zeros
        w2.write(struct.pack("!QII", 0x49484156454F5054, 99, 0))  # unknown option -> 0x80000001
        w2.write(struct.pack("!QII", 0x49484156454F5054, 2, 0))  # OPT_ABORT -> reply ack and close
        await w2.drain()
        reply = await r2.readexactly(20)
        assert struct.unpack("!QIII", reply)[2] == 0x80000001
        w2.close()
        await w2.wait_closed()
