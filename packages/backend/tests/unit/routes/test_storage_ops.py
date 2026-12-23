"""
Backend module tests for Slice 21 storage pools, policies, ISO library/attach, disk move and OVA export/import.
"""

import hashlib
import io
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from compute_support import HOST, PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume
from sqlalchemy import update

from virtbyte_agent.domain.hardware import ISO_TARGET, Layout, Paths, build_domain, domain_targets
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy, LifecycleStores
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import ManagedVm, VirtualDisk
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_ISO_HOTSWAP,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import HardwareProfile
from virtbyte_contracts.observation import NodeObservation, VmRuntimeState
from virtbyte_contracts.storage import HostPoolResult, StoragePoolCreateSpec, VolumeCreateSpec, VolumeEntry

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
POOL_A_UUID = UUID("44444444-4444-4444-4444-444444444444")
POOL_B_UUID = UUID("55555555-5555-5555-5555-555555555555")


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


class _StubStorageAgents:
    def __init__(self, ova_store: OvaStore) -> None:
        self.ova_store = ova_store
        self.volumes: list[VolumeEntry] = []

    async def define_storage_pool(self, endpoint: str, *, pin: bytes, spec: StoragePoolCreateSpec) -> HostPoolResult:
        return HostPoolResult(
            uuid=POOL_B_UUID,
            name=spec.name,
            pool_type=spec.pool_type,
            target_path=spec.target_path,
            state="RUNNING",
            capacity_bytes=500 * (1 << 30),
            allocation_bytes=0,
            available_bytes=500 * (1 << 30),
        )

    async def refresh_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> HostPoolResult:
        return HostPoolResult(
            uuid=pool_uuid,
            name="pool-b",
            pool_type="netfs",
            target_path="/mnt/nfs",
            state="RUNNING",
            capacity_bytes=500 * (1 << 30),
            allocation_bytes=0,
            available_bytes=500 * (1 << 30),
        )

    async def delete_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> None:
        return None

    async def list_pool_volumes(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> list[VolumeEntry]:
        return list(self.volumes)

    async def create_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCreateSpec
    ) -> VolumeEntry:
        entry = VolumeEntry(
            name=spec.name,
            path=f"/mnt/nfs/{spec.name}",
            volume_type="file",
            format=spec.format,
            capacity_bytes=spec.capacity_bytes,
            allocation_bytes=0,
        )
        self.volumes.append(entry)
        return entry

    async def delete_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, wipe: bool = False
    ) -> None:
        self.volumes = [v for v in self.volumes if v.name != volume_name]

    async def read_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> bytes:
        return self.ova_store.archive_path(export_id).read_bytes()

    async def delete_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> None:
        self.ova_store.delete_export(export_id)

    async def ensure_image(self, *args: object, **kwargs: object) -> None:
        return None

    async def command(self, *args: object, **kwargs: object) -> None:
        return None

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


def _make_ova_bytes() -> bytes:
    disk_data = b"OVA-QCOW2-TEST-DATA" * 16
    disk_sha = hashlib.sha256(disk_data).hexdigest()
    ovf = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1"'
        b' xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData">'
        b'<References><File href="boot.qcow2" id="file1" size="304"/></References>'
        b'<VirtualSystem ovf:id="imported-ova" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1">'
        b"<Name>imported-ova</Name>"
        b"<VirtualHardwareSection>"
        b"<Item><rasd:ResourceType>3</rasd:ResourceType><rasd:VirtualQuantity>2</rasd:VirtualQuantity></Item>"
        b"<Item><rasd:ResourceType>4</rasd:ResourceType><rasd:VirtualQuantity>2048</rasd:VirtualQuantity></Item>"
        b"</VirtualHardwareSection></VirtualSystem></Envelope>"
    )
    mf = f"SHA256(boot.qcow2)= {disk_sha}\n".encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in (("app.ovf", ovf), ("app.mf", mf), ("boot.qcow2", disk_data)):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


async def test_storage_pools_browser_policies_iso_disk_move_and_ova(world: World, tmp_path: Path) -> None:
    store_root = tmp_path / "backend_images"
    store_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    image_store = ImageStore(store_root)
    world.local.app.state.image_store = image_store

    pool_a = await world.libvirt.define_pool(
        f"<pool type='dir'><name>pool-a</name><uuid>{POOL_A_UUID}</uuid><target><path>/pool-a</path></target></pool>"
    )
    pool_b = await world.libvirt.define_pool(
        f"<pool type='netfs'><name>pool-b</name><uuid>{POOL_B_UUID}</uuid>"
        "<source><host name='10.0.0.10'/><dir path='/nfs'/><format type='nfs'/></source>"
        "<target><path>/mnt/nfs</path></target></pool>"
    )
    net = await world.libvirt.define_network(
        "<network><name>default</name><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await world.libvirt.start_pool(pool_a)
    await world.libvirt.start_pool(pool_b)
    await world.libvirt.start_network(net)

    ova_store = OvaStore(tmp_path / "ova")
    world.local.app.state.agents = _StubStorageAgents(ova_store)
    headers = await _csrf(world.local)

    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(world.local.clock().timestamp() * 1000),
            "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN],
            "host": HOST,
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [
                    {
                        "uuid": str(world.guest),
                        "name": "web",
                        "state": "stopped",
                        "vcpus": 2,
                        "memory_bytes": 512 * (1 << 20),
                    }
                ],
                "storage_pools": [
                    {
                        "uuid": str(POOL_A_UUID),
                        "name": "pool-a",
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 200 * (1 << 30),
                        "allocation_bytes": 0,
                        "available_bytes": 200 * (1 << 30),
                        "target_path": "/pool-a",
                    },
                    {
                        "uuid": str(POOL_B_UUID),
                        "name": "pool-b",
                        "type": "netfs",
                        "state": "running",
                        "capacity_bytes": 500 * (1 << 30),
                        "allocation_bytes": 0,
                        "available_bytes": 500 * (1 << 30),
                        "target_path": "/mnt/nfs",
                    },
                ],
            },
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, obs)

    created_pool = await world.local.browser.post(
        "/api/v1/storage/pools",
        json={
            "node_id": str(world.node_id),
            "name": "nfs-b",
            "pool_type": "netfs",
            "target_path": "/mnt/nfs",
            "source_host": "10.0.0.10",
            "source_path": "/exports/vms",
        },
        headers=headers,
    )
    assert created_pool.status_code == 201 and created_pool.json()["pool_type"] == "netfs"

    vol_created = await world.local.browser.post(
        f"/api/v1/storage/pools/{world.node_id}/{POOL_B_UUID}/volumes",
        json={"name": "extra.qcow2", "capacity_gib": 5, "format": "qcow2"},
        headers=headers,
    )
    assert vol_created.status_code == 201
    vols = await world.local.browser.get(f"/api/v1/storage/pools/{world.node_id}/{POOL_B_UUID}/volumes")
    assert [v["name"] for v in vols.json()] == ["extra.qcow2"]

    policy = await world.local.browser.post(
        "/api/v1/storage/policies",
        json={"name": "dir-only", "pool_types": ["dir"], "disk_cache": "none", "disk_discard": "unmap"},
        headers=headers,
    )
    assert policy.status_code == 201
    policy_id = policy.json()["id"]

    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm: Json = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm["id"])
    root_vol = f"virtbyte-{vm_id}-root.qcow2"

    volumes_mem: dict[tuple[str, str], bytes] = {(str(POOL_A_UUID), root_vol): b"ROOT-DISK-BYTES" * 16}

    async def fake_dl(pool: object, volume: object, *_a: object, **_k: object) -> _MemReadStream:
        return _MemReadStream(volumes_mem[(str(pool), str(volume))])

    async def fake_ul(pool: object, volume: object, *_a: object, **_k: object) -> _MemWriteStream:
        return _MemWriteStream(volumes_mem, str(pool), str(volume))

    async def fake_vol_path(pool: object, volume: object) -> str:
        prefix = "/pool-a" if str(pool) == str(POOL_A_UUID) else "/mnt/nfs"
        return f"{prefix}/{volume}"

    world.libvirt.download_pool_volume = fake_dl  # type: ignore[assignment]
    world.libvirt.upload_pool_volume = fake_ul  # type: ignore[assignment]
    world.libvirt.get_pool_volume_path = fake_vol_path  # type: ignore[method-assign]
    await world.libvirt.create_pool_volume(
        POOL_A_UUID, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 20))
    )
    await world.libvirt.define_domain(
        build_domain(
            Layout(
                name="web",
                uuid=world.guest,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool-a/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:11:22:33",
                kvm=True,
            )
        )
    )

    pools_resp = (await world.local.browser.get("/api/v1/storage/pools")).json()["items"]
    pool_a_row_id = next(p["id"] for p in pools_resp if p["pool_uuid"] == str(POOL_A_UUID))
    pool_b_row_id = next(p["id"] for p in pools_resp if p["pool_uuid"] == str(POOL_B_UUID))

    disk = VirtualDisk(
        project_id=PROJECT,
        vm_id=vm_id,
        pool_id=UUID(pool_a_row_id),
        volume_name=root_vol,
        role="root",
        slot=0,
        capacity_bytes=1 << 20,
        state="READY",
    )
    async with world.local.services.database.transaction() as session:
        session.add(disk)
        await session.execute(
            update(ManagedVm)
            .where(ManagedVm.id == vm_id)
            .values(origin="provisioned", storage_policy_id=UUID(policy_id))
        )

    iso_bytes = b"ISO9660-IMAGE" * 32
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    reserved_iso = await world.local.browser.post(
        f"{BASE}/storage/isos",
        json={"name": "installer.iso", "sha256": iso_sha, "size_bytes": len(iso_bytes)},
        headers=headers,
    )
    assert reserved_iso.status_code == 202
    iso_id = reserved_iso.json()["id"]

    uploaded_iso = await world.local.browser.put(
        f"{BASE}/storage/isos/{iso_id}/content",
        content=iso_bytes,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert uploaded_iso.status_code == 200 and uploaded_iso.json()["state"] == "READY"

    agent_cache = ImageCache(tmp_path / "agent_cache")
    agent_cache.path(iso_sha).parent.mkdir(parents=True, exist_ok=True)
    agent_cache.path(iso_sha).write_bytes(iso_bytes)
    lifecycle = Lifecycle(
        world.libvirt,
        LifecyclePolicy(
            frozenset({POOL_A_UUID, POOL_B_UUID}),
            LifecyclePermissions(allow_delete=False, allow_cleanup=False, allow_online_ops=True),
            networks=frozenset({UUID(str(net.uuid))}),
        ),
        journal=world.journal,
        stores=LifecycleStores(ova_store=ova_store, image_cache=agent_cache),
    )
    world.agents.executor = CommandExecutor(
        world.libvirt, world.journal, CommandPolicy(world.node_id), GuestHandlers(lifecycle=lifecycle)
    )
    world.engine = TaskEngine(
        world.local.services.database,
        world.agents,
        TaskEngineOptions(world.local.clock, interval=1, concurrency=4, jitter=lambda: 1.0),
        store=image_store,
    )

    attached = await world.local.post(
        f"{BASE}/vms/{vm_id}/iso/attach",
        {"iso_image_id": iso_id, "expected_generation": vm["generation"]},
        key(),
    )
    assert attached.status_code == 202
    refused_delete = await world.local.browser.delete(f"{BASE}/storage/isos/{iso_id}", headers=headers)
    assert refused_delete.status_code == 409 and "IN_USE" in refused_delete.json()["detail"]
    await world.engine.run_once()
    vm_after_iso = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    assert vm_after_iso["iso_image_id"] == iso_id
    mounted_delete = await world.local.browser.delete(f"{BASE}/storage/isos/{iso_id}", headers=headers)
    assert mounted_delete.status_code == 409

    domain_iso = await world.libvirt.lookup_domain(world.guest)
    assert ISO_TARGET in domain_targets(domain_iso)

    # Eject and remount on the running guest; the durable task updates only ISO metadata.
    world.libvirt.is_domain_persistent = AsyncMock(return_value=True)  # type: ignore[method-assign]
    await world.libvirt.start_domain(world.guest)
    assert obs.hypervisor is not None
    running = obs.model_copy(
        update={
            "capabilities": [*obs.capabilities, CAPABILITY_ISO_HOTSWAP],
            "hypervisor": obs.hypervisor.model_copy(
                update={"vms": [obs.hypervisor.vms[0].model_copy(update={"state": VmRuntimeState.RUNNING})]}
            ),
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, running)
    for media_id in (None, iso_id):
        changed = await world.local.post(
            f"{BASE}/vms/{vm_id}/iso/attach",
            {"iso_image_id": media_id, "expected_generation": vm_after_iso["generation"]},
            key(),
        )
        assert changed.status_code == 202, changed.text
        await world.engine.run_once()
        updated = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
        assert updated["iso_image_id"] == media_id
        assert updated["vcpus"] == vm_after_iso["vcpus"] and updated["hardware"] == vm_after_iso["hardware"]
        assert updated["observed_state"] == "running"
        vm_after_iso = updated
    await world.libvirt.destroy_domain(world.guest)
    await world.local.services.nodes.record_observation(world.node_id, obs)

    # Storage policy requires 'dir', so moving onto netfs pool-b returns 409 mismatch.
    policy_refused = await world.local.post(
        f"{BASE}/vms/{vm_id}/disks/{disk.id}/move",
        {"target_pool_id": str(pool_b_row_id), "expected_generation": vm_after_iso["generation"]},
        key(),
    )
    assert policy_refused.status_code == 409

    # Clear policy constraint, then move disk from pool-a to pool-b cleanly.
    async with world.local.services.database.transaction() as session:
        await session.execute(update(ManagedVm).where(ManagedVm.id == vm_id).values(storage_policy_id=None))

    moved = await world.local.post(
        f"{BASE}/vms/{vm_id}/disks/{disk.id}/move",
        {"target_pool_id": str(pool_b_row_id), "expected_generation": vm_after_iso["generation"]},
        key(),
    )
    assert moved.status_code == 202
    await world.engine.run_once()
    disks_after = (await world.local.browser.get(f"{BASE}/disks")).json()["items"]
    moved_row = next(d for d in disks_after if d["id"] == str(disk.id))
    assert moved_row["pool_id"] == str(pool_b_row_id)

    vm_after_move = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    ova_exp = await world.local.post(
        f"{BASE}/vms/{vm_id}/ova-exports",
        {"name": "vm-release", "expected_generation": vm_after_move["generation"]},
        key(),
    )
    assert ova_exp.status_code == 202
    export_id = ova_exp.json()["export_id"]
    await world.engine.run_once()

    exports_list = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/ova-exports")).json()
    assert len(exports_list) == 1 and exports_list[0]["state"] == "READY"
    dl = await world.local.browser.get(f"{BASE}/vms/{vm_id}/ova-exports/{export_id}/download")
    assert dl.status_code == 200 and dl.content == ova_store.archive_path(UUID(export_id)).read_bytes()

    ova_payload = _make_ova_bytes()
    imported = await world.local.browser.post(
        f"{BASE}/storage/ova/import",
        content=ova_payload,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert imported.status_code == 201
    imp_body = imported.json()
    assert imp_body["vcpus"] == 2 and imp_body["memory_mib"] == 2048 and imp_body["image_state"] == "PENDING"

    assert (
        await world.local.browser.delete(f"/api/v1/storage/policies/{policy_id}", headers=headers)
    ).status_code == 204
    assert (
        await world.local.browser.delete(f"/api/v1/storage/pools/{world.node_id}/{POOL_B_UUID}", headers=headers)
    ).status_code == 204


async def test_image_storage_status_and_runtime_configuration(world: World, tmp_path: Path) -> None:
    headers = await _csrf(world.local)
    world.local.app.state.image_store = None

    initial = await world.local.browser.get("/api/v1/storage/image-storage")
    assert initial.status_code == 200
    assert initial.json()["configured"] is False
    assert initial.json()["source"] == "unconfigured"

    payload = b"iso-test-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    blocked = await world.local.browser.post(
        f"{BASE}/storage/isos",
        json={"name": "test.iso", "sha256": sha, "size_bytes": len(payload)},
        headers=headers,
    )
    assert blocked.status_code == 503
    assert "image storage is not configured" in blocked.json()["detail"]

    bad = await world.local.browser.put(
        "/api/v1/storage/image-storage",
        json={"image_dir": "relative/path"},
        headers=headers,
    )
    assert bad.status_code == 422

    missing_parent = await world.local.browser.put(
        "/api/v1/storage/image-storage",
        json={"image_dir": str(tmp_path / "missing-parent" / "isos")},
        headers=headers,
    )
    assert missing_parent.status_code == 422
    assert "does not exist" in missing_parent.json()["detail"]

    target_dir = tmp_path / "configured-images"
    configured = await world.local.browser.put(
        "/api/v1/storage/image-storage",
        json={"image_dir": str(target_dir)},
        headers=headers,
    )
    assert configured.status_code == 200
    cfg_body = configured.json()
    assert cfg_body["configured"] is True
    assert cfg_body["source"] == "database"
    assert cfg_body["image_dir"] == str(target_dir)

    reserved = await world.local.browser.post(
        f"{BASE}/storage/isos",
        json={"name": "test.iso", "sha256": sha, "size_bytes": len(payload)},
        headers=headers,
    )
    assert reserved.status_code == 202
    iso_id = reserved.json()["id"]

    uploaded = await world.local.browser.put(
        f"{BASE}/storage/isos/{iso_id}/content",
        content=payload,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["state"] == "READY"
