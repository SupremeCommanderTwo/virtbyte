"""
Agent module tests for Slice 21: host pools (dir/NFS/iSCSI/LVM), volume browser, ISO CD-ROM, disk move & OVA export.
"""

import asyncio
import hashlib
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.rpc.errors import ErrorNumber, NotSupportedError
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.network import Network
from libvirtpy.xml.storage import Volume

from packages.agent.tests.unit.command_support import make_command
from virtbyte_agent.domain.hardware import ISO_TARGET, Layout, Paths, build_domain, domain_targets
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.image_validator import ValidatedDiskImage
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy, LifecycleStores
from virtbyte_agent.services.storage import HostStorageService
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN, OVA_PATH, STORAGE_POOLS_PATH
from virtbyte_contracts.commands import (
    BackupDiskSpec,
    CommandKind,
    CommandOutcome,
    ConfigureSpec,
    DiskMoveSpec,
    HardwareProfile,
    OvaExportSpec,
)
from virtbyte_contracts.storage import (
    DiskIoTuneSpec,
    DiskReclaimSpec,
    IsoSource,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
)


class _MemReadStream:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0

    async def read(self, n: int) -> bytes:
        chunk = self._payload[self._offset : self._offset + n]
        self._offset += len(chunk)
        return chunk

    async def close(self) -> None:
        return None


class _MemWriteStream:
    def __init__(self, volumes: dict[tuple[str, str], bytes], pool_key: str, name: str) -> None:
        self._buf = bytearray()
        self._volumes = volumes
        self._pool_key = pool_key
        self._name = name

    async def write(self, chunk: bytes) -> None:
        self._buf.extend(chunk)

    async def close(self) -> None:
        self._volumes[(self._pool_key, self._name)] = bytes(self._buf)


async def test_host_storage_pools_and_volume_browser_over_http(tmp_path: Path) -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    ova_store = OvaStore(tmp_path / "ova")

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(client_factory, AgentComponents(storage_factory=HostStorageService, ova_store=ova_store))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        obs = (await http.get("/v1/observation")).json()
        assert CAPABILITY_STORAGE_ADMIN in obs["capabilities"]

        for spec in (
            {
                "name": "nfs-fast",
                "pool_type": "netfs",
                "target_path": "/mnt/nfs",
                "source_host": "10.0.0.10",
                "source_path": "/exports/vm",
            },
            {
                "name": "iscsi-san",
                "pool_type": "iscsi",
                "target_path": "/dev/disk/by-path",
                "source_host": "10.0.0.20",
                "source_port": 3260,
                "source_path": "iqn.2026-01.org:san",
            },
            {
                "name": "lvm-vg",
                "pool_type": "logical",
                "target_path": "/dev/vg_vm",
                "source_name": "vg_vm",
                "source_devices": ["/dev/sdb"],
            },
        ):
            created = await http.post(STORAGE_POOLS_PATH, json=spec)
            assert created.status_code == 200
            body = created.json()
            assert body["pool_type"] == spec["pool_type"]
            assert body["name"] == spec["name"]

        dir_pool = await http.post(
            STORAGE_POOLS_PATH,
            json={"name": "dir-pool", "pool_type": "dir", "target_path": "/var/lib/libvirt/pool"},
        )
        assert dir_pool.status_code == 200
        pool_uuid = dir_pool.json()["uuid"]

        vol = await http.post(
            f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes",
            json={"name": "data-1.qcow2", "capacity_bytes": 1 << 30, "format": "qcow2"},
        )
        assert vol.status_code == 200
        assert vol.json()["name"] == "data-1.qcow2"

        listed = await http.get(f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes")
        assert [v["name"] for v in listed.json()] == ["data-1.qcow2"]

        deleted_vol = await http.delete(f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/data-1.qcow2")
        assert deleted_vol.status_code == 204
        assert (await http.get(f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes")).json() == []

        removed_pool = await http.delete(f"{STORAGE_POOLS_PATH}/{pool_uuid}")
        assert removed_pool.status_code == 204
    await client.close()


async def test_lifecycle_iso_disk_move_and_ova_export(tmp_path: Path) -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    pool_a = await client.define_pool(
        "<pool type='dir'><name>pool-a</name><target><path>/pool-a</path></target></pool>"
    )
    pool_b = await client.define_pool(
        "<pool type='dir'><name>pool-b</name><target><path>/pool-b</path></target></pool>"
    )
    await client.start_pool(pool_a)
    await client.start_pool(pool_b)
    net = await client.define_network(
        "<network><name>default</name><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await client.start_network(net)

    pool_a_uuid = UUID(str(pool_a.uuid))
    pool_b_uuid = UUID(str(pool_b.uuid))
    vm_id = uuid4()
    libvirt_uuid = uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    await client.create_pool_volume(pool_a_uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 20)))

    domain = build_domain(
        Layout(
            name="move-vm",
            uuid=libvirt_uuid,
            vcpus=2,
            memory_mib=1024,
            hardware=HardwareProfile(),
            paths=Paths(root=f"/pool-a/{root_vol}", data=[]),
            network="default",
            mac="52:54:00:11:22:33",
            kvm=True,
        )
    )
    await client.define_domain(domain)

    volumes: dict[tuple[str, str], bytes] = {(str(pool_a_uuid), root_vol): b"ROOT-IMAGE-PAYLOAD" * 10}

    async def fake_download(pool: object, volume: object, *_args: object, **_kwargs: object) -> _MemReadStream:
        return _MemReadStream(volumes[(str(pool), str(volume))])

    async def fake_upload(pool: object, volume: object, *_args: object, **_kwargs: object) -> _MemWriteStream:
        return _MemWriteStream(volumes, str(pool), str(volume))

    async def fake_vol_path(pool: object, volume: object) -> str:
        prefix = "/pool-a" if str(pool) == str(pool_a_uuid) else "/pool-b"
        return f"{prefix}/{volume}"

    client.download_pool_volume = fake_download  # type: ignore[assignment]
    client.upload_pool_volume = fake_upload  # type: ignore[assignment]
    client.get_pool_volume_path = fake_vol_path  # type: ignore[method-assign]

    cache = ImageCache(tmp_path / "cache")
    iso_bytes = b"ISO9660-CDROM-PAYLOAD" * 8
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    cache.path(iso_sha).parent.mkdir(parents=True, exist_ok=True)
    cache.path(iso_sha).write_bytes(iso_bytes)

    ova_store = OvaStore(tmp_path / "ova")
    lifecycle = Lifecycle(
        client,
        LifecyclePolicy(
            frozenset({pool_a_uuid, pool_b_uuid}),
            LifecyclePermissions(allow_delete=False, allow_cleanup=False),
            networks=frozenset({UUID(str(net.uuid))}),
        ),
        stores=LifecycleStores(ova_store=ova_store, image_cache=cache),
    )

    iso_spec = IsoSource(iso_id=uuid4(), sha256=iso_sha, file_bytes=len(iso_bytes))
    cfg_spec = ConfigureSpec(
        vcpus=2,
        memory_mib=1024,
        hardware=HardwareProfile(),
        storage_pool_uuid=pool_a_uuid,
        data_disk_count=0,
        has_seed=False,
        iso=iso_spec,
    )
    cfg_resp = await lifecycle.configure(make_command(CommandKind.CONFIGURE, vm_id, libvirt_uuid, configure=cfg_spec))
    assert cfg_resp.outcome is CommandOutcome.SUCCEEDED
    defined_after_iso = await client.lookup_domain(libvirt_uuid)
    assert ISO_TARGET in domain_targets(defined_after_iso)

    moved_cfg = cfg_spec.model_copy(update={"storage_pool_uuid": pool_b_uuid})
    move_spec = DiskMoveSpec(
        disk_id=uuid4(),
        volume_name=root_vol,
        source_pool_uuid=pool_a_uuid,
        target_pool_uuid=pool_b_uuid,
        capacity_bytes=1 << 20,
        configure=moved_cfg,
    )
    move_resp = await lifecycle.move_disk(make_command(CommandKind.DISK_MOVE, vm_id, libvirt_uuid, disk_move=move_spec))
    assert move_resp.outcome is CommandOutcome.SUCCEEDED
    assert (str(pool_b_uuid), root_vol) in volumes
    defined_after_move = await client.lookup_domain(libvirt_uuid)
    disk_files = [d.source.file for d in (defined_after_move.devices.disks if defined_after_move.devices else [])]  # type: ignore[union-attr]
    assert f"/pool-b/{root_vol}" in disk_files

    export_id = uuid4()
    ova_spec = OvaExportSpec(
        export_id=export_id,
        vm_name="move-vm",
        vcpus=2,
        memory_mib=1024,
        disks=[BackupDiskSpec(role="root", slot=0, storage_pool_uuid=pool_b_uuid, volume_name=root_vol)],
    )
    ova_resp = await lifecycle.export_ova(
        make_command(CommandKind.OVA_EXPORT, vm_id, libvirt_uuid, ova_export=ova_spec)
    )
    assert ova_resp.outcome is CommandOutcome.SUCCEEDED
    assert ova_resp.ova_bytes and ova_resp.ova_sha256

    archive_path = ova_store.archive_path(export_id)
    with tarfile.open(archive_path, "r:") as tf:
        names = tf.getnames()
    assert names == ["move-vm.ovf", "move-vm.mf", root_vol]

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(client_factory, AgentComponents(ova_store=ova_store))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        dl = await http.get(f"{OVA_PATH}/{export_id}")
        assert dl.status_code == 200
        assert dl.content == archive_path.read_bytes()
        deleted = await http.delete(f"{OVA_PATH}/{export_id}")
        assert deleted.status_code == 204
        assert not archive_path.exists()


async def test_agent_live_storage_vmotion_qos_trim_and_discovery(tmp_path: Path) -> None:
    """
    Verify live DISK_MOVE (Storage vMotion), per-disk I/O QoS, TRIM, and storage source discovery.
    """
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    storage_svc = HostStorageService(client)
    pool_a = await storage_svc.apply_pool(StoragePoolCreateSpec(name="live-a", pool_type="dir", target_path="/live-a"))
    pool_b = await storage_svc.apply_pool(StoragePoolCreateSpec(name="live-b", pool_type="dir", target_path="/live-b"))
    net = await client.define_network(Network(name="default", uuid=str(uuid4())))
    await client.start_network(net)

    vm_id = uuid4()
    libvirt_uuid = uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"

    async def fake_vol_path(pool: object, volume: object) -> str:
        prefix = "/live-a" if str(pool) == str(pool_a.uuid) else "/live-b"
        return f"{prefix}/{volume}"

    client.get_pool_volume_path = fake_vol_path  # type: ignore[method-assign]

    await client.create_pool_volume(pool_a.uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 20)))
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="live-vm",
                uuid=libvirt_uuid,
                vcpus=2,
                memory_mib=1024,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/live-a/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:aa:bb:cc",
                kvm=False,
            )
        )
    )
    await client.start_domain(dom)

    journal = CommandJournal(tmp_path / "live-journal.db")
    try:
        lifecycle = Lifecycle(
            client,
            LifecyclePolicy(
                frozenset({pool_a.uuid, pool_b.uuid}),
                LifecyclePermissions(allow_delete=False, allow_cleanup=False),
                networks=frozenset({UUID(str(net.uuid))}),
            ),
            journal=journal,
        )
        moved_cfg = ConfigureSpec(
            vcpus=2,
            memory_mib=1024,
            hardware=HardwareProfile(),
            storage_pool_uuid=pool_b.uuid,
            data_disk_count=0,
            has_seed=False,
        )
        live_spec = DiskMoveSpec(
            disk_id=uuid4(),
            volume_name=root_vol,
            source_pool_uuid=pool_a.uuid,
            target_pool_uuid=pool_b.uuid,
            capacity_bytes=1 << 20,
            configure=moved_cfg,
            live=True,
        )
        resp = await lifecycle.move_disk(make_command(CommandKind.DISK_MOVE, vm_id, libvirt_uuid, disk_move=live_spec))
        assert resp.outcome is CommandOutcome.SUCCEEDED
        assert resp.stage == "disk-live-moved"

        pivoted = await client.lookup_domain(libvirt_uuid)
        assert pivoted.devices is not None
        assert pivoted.devices.disks[0].source is not None
        assert getattr(pivoted.devices.disks[0].source, "file", None) == f"/live-b/{root_vol}"

        tune = await storage_svc.apply_disk_io_tune(
            DiskIoTuneSpec(
                libvirt_uuid=libvirt_uuid, device_target="vda", read_iops_sec=2500, write_iops_sec=1500, live=True
            )
        )
        assert tune.read_iops_sec == 2500 and tune.applied_live is True
        applied_tune = await client.get_domain_block_io_tune(libvirt_uuid, "vda")
        assert applied_tune["read_iops_sec"] == 2500 and applied_tune["write_iops_sec"] == 1500

        trimmed = await storage_svc.reclaim_domain_filesystems(
            DiskReclaimSpec(libvirt_uuid=libvirt_uuid, mount_point="/")
        )
        assert trimmed.trimmed is True
        assert trimmed.detail == "Filesystem TRIM/UNMAP executed on guest"
        assert fake._fstrim_calls == [("live-vm", "/", 0, 0)]

        discovered = await storage_svc.discover_sources(
            StorageSourceDiscoverSpec(pool_type="netfs", source_host="nfs.example")
        )
        assert len(discovered) == 1
        assert discovered[0].source_host == "nfs.example" and discovered[0].source_path == "/export"
    finally:
        journal.close()
        await client.close()


async def test_agent_live_storage_vmotion_falls_back_when_block_copy_unsupported(tmp_path: Path) -> None:
    """
    Verify DISK_MOVE falls back to volume stream copy when hypervisor reports blockcopy unsupported.
    """
    client = AsyncLibvirtClient(AsyncFakeTransport(FakeLibvirt()))
    storage_svc = HostStorageService(client)
    pool_a = await storage_svc.apply_pool(StoragePoolCreateSpec(name="fb-a", pool_type="dir", target_path="/fb-a"))
    pool_b = await storage_svc.apply_pool(StoragePoolCreateSpec(name="fb-b", pool_type="dir", target_path="/fb-b"))
    net = await client.define_network(Network(name="default", uuid=str(uuid4())))
    await client.start_network(net)

    vm_id = uuid4()
    libvirt_uuid = uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    volumes: dict[tuple[str, str], bytes] = {(str(pool_a.uuid), root_vol): b"LIVE-DATA" * 4}

    async def fake_dl(pool: object, volume: object, *_a: object, **_k: object) -> _MemReadStream:
        return _MemReadStream(volumes[(str(pool), str(volume))])

    async def fake_ul(pool: object, volume: object, *_a: object, **_k: object) -> _MemWriteStream:
        return _MemWriteStream(volumes, str(pool), str(volume))

    async def fake_vol_path(pool: object, volume: object) -> str:
        prefix = "/fb-a" if str(pool) == str(pool_a.uuid) else "/fb-b"
        return f"{prefix}/{volume}"

    async def no_block_copy(*_a: object, **_k: object) -> None:
        raise NotSupportedError("block copy unsupported", code=ErrorNumber.NO_SUPPORT)

    client.download_pool_volume = fake_dl  # type: ignore[assignment]
    client.upload_pool_volume = fake_ul  # type: ignore[assignment]
    client.get_pool_volume_path = fake_vol_path  # type: ignore[method-assign]
    client.copy_domain_block = no_block_copy  # type: ignore[method-assign]

    await client.create_pool_volume(pool_a.uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 20)))
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="fb-vm",
                uuid=libvirt_uuid,
                vcpus=2,
                memory_mib=1024,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/fb-a/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:aa:bb:dd",
                kvm=False,
            )
        )
    )
    await client.start_domain(dom)

    journal = CommandJournal(tmp_path / "fb-journal.db")
    try:
        lifecycle = Lifecycle(
            client,
            LifecyclePolicy(
                frozenset({pool_a.uuid, pool_b.uuid}),
                LifecyclePermissions(allow_delete=False, allow_cleanup=False),
                networks=frozenset({UUID(str(net.uuid))}),
            ),
            journal=journal,
        )
        moved_cfg = ConfigureSpec(
            vcpus=2,
            memory_mib=1024,
            hardware=HardwareProfile(),
            storage_pool_uuid=pool_b.uuid,
            data_disk_count=0,
            has_seed=False,
        )
        live_spec = DiskMoveSpec(
            disk_id=uuid4(),
            volume_name=root_vol,
            source_pool_uuid=pool_a.uuid,
            target_pool_uuid=pool_b.uuid,
            capacity_bytes=1 << 20,
            configure=moved_cfg,
            live=True,
        )
        resp = await lifecycle.move_disk(make_command(CommandKind.DISK_MOVE, vm_id, libvirt_uuid, disk_move=live_spec))
        assert resp.outcome is CommandOutcome.SUCCEEDED
        assert resp.stage == "disk-live-moved"
        assert (str(pool_b.uuid), root_vol) in volumes
    finally:
        journal.close()
        await client.close()


async def test_agent_pool_volume_upload_download_clone_resize_and_wipe(tmp_path: Path) -> None:
    """
    Verify agent HTTP endpoints for pool volume upload (ISO + validated image), download, clone, resize, and wipe.
    """
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    storage_svc = HostStorageService(client)
    pool_a = await storage_svc.apply_pool(StoragePoolCreateSpec(name="pool-a", pool_type="dir", target_path="/pool-a"))
    pool_b = await storage_svc.apply_pool(StoragePoolCreateSpec(name="pool-b", pool_type="dir", target_path="/pool-b"))

    volumes: dict[tuple[str, str], bytes] = {}
    wiped: list[tuple[str, str]] = []
    resized: list[tuple[str, str, int]] = []

    async def fake_dl(pool: object, volume: object, *_a: object, **_k: object) -> _MemReadStream:
        return _MemReadStream(volumes[(str(pool), str(volume))])

    async def fake_ul(pool: object, volume: object, *_a: object, **_k: object) -> _MemWriteStream:
        return _MemWriteStream(volumes, str(pool), str(volume))

    async def fake_clone(
        pool: object, volume: Volume, source_vol: object, *, source_pool: object | None = None, **_k: object
    ) -> Volume:
        name = volume.name
        created = await client.create_pool_volume(pool, Volume(type="file", name=name, capacity=volume.capacity))  # type: ignore[arg-type]
        src_p = source_pool if source_pool is not None else pool
        volumes[(str(pool), name)] = volumes[(str(src_p), str(source_vol))]
        return created

    async def fake_resize(pool: object, volume: object, capacity: int, *_a: object, **_k: object) -> None:
        resized.append((str(pool), str(volume), capacity))

    async def fake_wipe(pool: object, volume: object, *_a: object, **_k: object) -> None:
        wiped.append((str(pool), str(volume)))

    dyn_client: Any = client
    dyn_client.download_pool_volume = fake_dl
    dyn_client.upload_pool_volume = fake_ul
    dyn_client.create_pool_volume_from = fake_clone
    dyn_client.resize_pool_volume = fake_resize
    dyn_client.wipe_pool_volume = fake_wipe

    app = create_app(
        lambda: _return_client(client),
        AgentComponents(storage_factory=HostStorageService, ova_store=OvaStore(tmp_path / "ova")),
    )
    iso_payload = b"CD001-VIRTBYTE-ISO-CONTENT" * 8
    iso_sha = hashlib.sha256(iso_payload).hexdigest()
    norm_qcow = b"QFI\xfb-NORMALIZED-IMAGE"
    norm_sha = hashlib.sha256(norm_qcow).hexdigest()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        uploaded = await http.put(
            f"{STORAGE_POOLS_PATH}/{pool_a.uuid}/volumes/install.iso/content",
            params={"fmt": "raw", "sha256": iso_sha, "validate_image": "false"},
            content=iso_payload,
            headers={"content-length": str(len(iso_payload))},
        )
        assert uploaded.status_code == 200
        assert uploaded.json()["sha256"] == iso_sha
        assert volumes[(str(pool_a.uuid), "install.iso")] == iso_payload

        downloaded = await http.get(f"{STORAGE_POOLS_PATH}/{pool_a.uuid}/volumes/install.iso/content")
        assert downloaded.status_code == 200
        assert downloaded.content == iso_payload

        raw_img = b"RAW-DISK-UPLOAD" * 4
        raw_sha = hashlib.sha256(raw_img).hexdigest()

        async def fake_validate(
            _chunks: object, _declared_length: int, **_kw: object
        ) -> tuple[ValidatedDiskImage, Path]:
            ws = tmp_path / "val-work"
            ws.mkdir(parents=True, exist_ok=True)
            out_path = ws / "normalized.qcow2"
            out_path.write_bytes(norm_qcow)
            return (
                ValidatedDiskImage(
                    path=out_path,
                    sha256=norm_sha,
                    file_bytes=len(norm_qcow),
                    virtual_bytes=10 * (1 << 30),
                    source_format="qcow2",
                ),
                ws,
            )

        with patch("virtbyte_agent.services.volume_upload.validate_and_normalize_image", side_effect=fake_validate):
            img_res = await http.put(
                f"{STORAGE_POOLS_PATH}/{pool_a.uuid}/volumes/ubuntu.qcow2/content",
                params={"fmt": "qcow2", "sha256": raw_sha, "validate_image": "true"},
                content=raw_img,
                headers={"content-length": str(len(raw_img))},
            )
        assert img_res.status_code == 200
        img_body = img_res.json()
        assert img_body["sha256"] == norm_sha
        assert img_body["virtual_bytes"] == 10 * (1 << 30)
        assert volumes[(str(pool_a.uuid), "ubuntu.qcow2")] == norm_qcow

        cloned = await http.post(
            f"{STORAGE_POOLS_PATH}/{pool_b.uuid}/volumes/clone",
            json={
                "source_pool_uuid": str(pool_a.uuid),
                "source_volume_name": "ubuntu.qcow2",
                "target_volume_name": "ubuntu-clone.qcow2",
            },
        )
        assert cloned.status_code == 200
        assert volumes[(str(pool_b.uuid), "ubuntu-clone.qcow2")] == norm_qcow

        grown = await http.patch(
            f"{STORAGE_POOLS_PATH}/{pool_b.uuid}/volumes/ubuntu-clone.qcow2",
            json={"capacity_bytes": 20 * (1 << 30)},
        )
        assert grown.status_code == 200
        assert resized == [(str(pool_b.uuid), "ubuntu-clone.qcow2", 20 * (1 << 30))]

        wiped_res = await http.delete(f"{STORAGE_POOLS_PATH}/{pool_b.uuid}/volumes/ubuntu-clone.qcow2?wipe=true")
        assert wiped_res.status_code == 204
        assert wiped == [(str(pool_b.uuid), "ubuntu-clone.qcow2")]
    await client.close()


async def _return_client(client: AsyncLibvirtClient) -> AsyncLibvirtClient:
    return client


async def test_agent_netfs_pool_respects_shared_uuid_and_nfs_version() -> None:
    """
    Verify netfs pool creation preserves caller-supplied pool_uuid and serializes NFS protocol version.
    """
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    storage_svc = HostStorageService(client)
    shared_uuid = uuid4()

    created = await storage_svc.apply_pool(
        StoragePoolCreateSpec(
            name="nfs-cluster",
            pool_type="netfs",
            target_path="/mnt/nfs-cluster",
            source_host="10.0.0.50",
            source_path="/exports/virtbyte",
            pool_uuid=shared_uuid,
            nfs_version="4.2",
        )
    )
    assert created.uuid == shared_uuid
    raw_pool = await client.lookup_pool(shared_uuid)
    assert raw_pool.source is not None
    assert raw_pool.source.protocol is not None
    assert raw_pool.source.protocol.ver == "4.2"
    await client.close()


async def test_agent_url_pull_and_stateless_ova_pool_import(tmp_path: Path) -> None:
    """
    Verify agent direct URL pull (ISO & qcow2 image, redirect + SSRF guard) and direct OVA-to-pool import.
    """
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    uploaded: dict[tuple[str, str], bytes] = {}

    async def fake_upload(pool_uuid: UUID, volume_name: str, offset: int, length: int) -> _MemWriteStream:
        assert offset == 0 and length > 0
        return _MemWriteStream(uploaded, str(pool_uuid), volume_name)

    client.upload_pool_volume = fake_upload  # type: ignore[method-assign, assignment]

    iso_bytes = b"ISO9660-IMAGE-BYTES"
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    cloud_raw = b"QCOW2-CLOUD-SOURCE"
    norm_qcow = b"QCOW2-NORMALIZED-BYTES"
    norm_sha = hashlib.sha256(norm_qcow).hexdigest()

    def remote_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect.iso":
            return httpx.Response(302, headers={"location": "https://cdn.example.test/ubuntu.iso"})

        if request.url.path == "/ubuntu.iso":
            return httpx.Response(200, content=iso_bytes, headers={"content-length": str(len(iso_bytes))})

        if request.url.path == "/ubuntu.img":
            return httpx.Response(200, content=cloud_raw, headers={"content-length": str(len(cloud_raw))})

        if request.url.path == "/to-local":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

        return httpx.Response(404)

    storage_svc = HostStorageService(
        client,
        work_dir=tmp_path / "work",
        http_transport=httpx.MockTransport(remote_handler),
    )

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(client_factory, AgentComponents(storage_factory=lambda _: storage_svc))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        pool_res = await http.post(
            STORAGE_POOLS_PATH,
            json={"name": "images-pool", "pool_type": "dir", "target_path": "/var/lib/libvirt/images"},
        )
        assert pool_res.status_code == 200
        pool_uuid = pool_res.json()["uuid"]

        iso_pull = await http.post(
            f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/pull",
            json={
                "source_url": "https://mirror.example.test/redirect.iso",
                "volume_name": "ubuntu-24.04.iso",
                "media_kind": "iso",
                "expected_sha256": iso_sha,
                "expected_bytes": len(iso_bytes),
            },
        )
        assert iso_pull.status_code == 200
        assert iso_pull.json()["sha256"] == iso_sha
        assert uploaded[(pool_uuid, "ubuntu-24.04.iso")] == iso_bytes

        bad_ssrf = await http.post(
            f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/pull",
            json={
                "source_url": "http://127.0.0.1:8080/secret",
                "volume_name": "bad.iso",
                "media_kind": "iso",
            },
        )
        assert bad_ssrf.status_code == 422

        bad_redirect_ssrf = await http.post(
            f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/pull",
            json={
                "source_url": "https://mirror.example.test/to-local",
                "volume_name": "bad-redir.iso",
                "media_kind": "iso",
            },
        )
        assert bad_redirect_ssrf.status_code == 422

        async def fake_validate_local(source_path: Path, workspace: Path, **_kw: Any) -> ValidatedDiskImage:
            def _write_norm() -> Path:
                assert source_path.is_file()
                out_path = workspace / "image.qcow2"
                out_path.write_bytes(norm_qcow)
                return out_path

            out_path = await asyncio.to_thread(_write_norm)
            return ValidatedDiskImage(
                path=out_path,
                sha256=norm_sha,
                file_bytes=len(norm_qcow),
                virtual_bytes=8 * (1 << 30),
                source_format="qcow2",
            )

        with patch("virtbyte_agent.services.storage.validate_local_image", side_effect=fake_validate_local):
            img_pull = await http.post(
                f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/pull",
                json={
                    "source_url": "https://cdn.example.test/ubuntu.img",
                    "volume_name": "noble-amd64.qcow2",
                    "media_kind": "image",
                },
            )
            assert img_pull.status_code == 200
            img_body = img_pull.json()
            assert img_body["sha256"] == norm_sha
            assert img_body["virtual_bytes"] == 8 * (1 << 30)
            assert uploaded[(pool_uuid, "noble-amd64.qcow2")] == norm_qcow

            # Build a tiny valid OVA archive with OVF + .mf manifest + disk payload
            ova_stage = tmp_path / "ova-stage"
            ova_stage.mkdir(parents=True, exist_ok=True)
            disk_src = ova_stage / "disk-1.vmdk"
            disk_src.write_bytes(b"VMDK-PAYLOAD")
            ovf_src = ova_stage / "appliance.ovf"
            ovf_src.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1">'
                '<References><File id="file1" href="disk-1.vmdk"/></References>'
                "<VirtualSystem><Name>web-appliance</Name>"
                "<VirtualHardwareSection>"
                "<Item><ResourceType>3</ResourceType><VirtualQuantity>4</VirtualQuantity></Item>"
                "<Item><ResourceType>4</ResourceType><VirtualQuantity>4096</VirtualQuantity></Item>"
                "</VirtualHardwareSection></VirtualSystem></Envelope>",
                encoding="utf-8",
            )
            mf_src = ova_stage / "appliance.mf"
            mf_src.write_text(f"SHA256(disk-1.vmdk)= {hashlib.sha256(b'VMDK-PAYLOAD').hexdigest()}\n", encoding="utf-8")
            ova_file = ova_stage / "appliance.ova"
            with tarfile.open(ova_file, "w") as tf:
                tf.add(ovf_src, arcname="appliance.ovf")
                tf.add(mf_src, arcname="appliance.mf")
                tf.add(disk_src, arcname="disk-1.vmdk")

            ova_bytes = ova_file.read_bytes()
            ova_res = await http.post(
                f"{STORAGE_POOLS_PATH}/{pool_uuid}/ova/import",
                params={"volume_name": "appliance-root.qcow2"},
                content=ova_bytes,
                headers={"content-length": str(len(ova_bytes))},
            )
            assert ova_res.status_code == 200
            ova_body = ova_res.json()
            assert ova_body["vm_name"] == "web-appliance"
            assert ova_body["vcpus"] == 4
            assert ova_body["memory_mib"] == 4096
            assert ova_body["disk_filename"] == "disk-1.vmdk"
            assert ova_body["upload"]["sha256"] == norm_sha
            assert uploaded[(pool_uuid, "appliance-root.qcow2")] == norm_qcow

    await client.close()


async def test_delete_missing_pool_volume_returns_404() -> None:
    """
    Verify deleting a missing pool volume or volume in an unknown pool returns 404 rather than 500.
    """
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    storage_svc = HostStorageService(client)
    pool = await storage_svc.apply_pool(
        StoragePoolCreateSpec(name="iso-pool", pool_type="dir", target_path="/iso-pool")
    )

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(client_factory, AgentComponents(storage_factory=HostStorageService))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        missing_vol = await http.delete(f"{STORAGE_POOLS_PATH}/{pool.uuid}/volumes/stuck-upload.iso")
        assert missing_vol.status_code == 404

        missing_pool = await http.delete(f"{STORAGE_POOLS_PATH}/{uuid4()}/volumes/stuck-upload.iso")
        assert missing_pool.status_code == 404

    await client.close()
