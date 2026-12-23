"""
Backend tests for pool-backed ISOs, pool-backed disk images, volume content/clone/resize/wipe, and cross-host relay.
"""

import hashlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend

from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_backend.domain.compute import COMMAND_DEADLINE, TaskStatus
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    ImageVersion,
    IsoImage,
    ManagedVm,
    Network,
    Node,
    OperationTask,
    StoragePool,
)
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_IMAGES,
    CAPABILITY_PROVISIONING,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import (
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ImageSource,
    ProvisionSpec,
)
from virtbyte_contracts.observation import NodeObservation
from virtbyte_contracts.storage import (
    AgentOvaImportResult,
    HostPoolResult,
    IsoSource,
    PoolUrlPullSpec,
    VolumeEntry,
    VolumeUploadResult,
    VolumeUploadSpec,
)

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
POOL_A_UUID = UUID("44444444-4444-4444-4444-444444444444")
POOL_B_UUID = UUID("55555555-5555-5555-5555-555555555555")


class _FullPoolStubAgents:
    def __init__(self, ova_store: OvaStore) -> None:
        self.ova_store = ova_store
        self.blobs: dict[tuple[str, UUID, str], bytes] = {}
        self.wiped: list[tuple[UUID, str]] = []
        self.resized: list[tuple[UUID, str, int]] = []
        self.relayed: list[tuple[str, str, int]] = []
        self.defined_pools: list[tuple[str, UUID | None, str | None]] = []
        self.deleted_pools: list[tuple[str, UUID]] = []
        self.commands: list[CommandRequest] = []

    async def define_storage_pool(self, endpoint: str, *, pin: bytes, spec: Any) -> HostPoolResult:
        assigned = spec.pool_uuid or POOL_B_UUID
        self.defined_pools.append((endpoint, assigned, getattr(spec, "nfs_version", None)))
        return HostPoolResult(
            uuid=assigned,
            name=spec.name,
            pool_type=spec.pool_type,
            target_path=spec.target_path,
            state="RUNNING",
            capacity_bytes=500 * (1 << 30),
            allocation_bytes=0,
            available_bytes=500 * (1 << 30),
        )

    async def delete_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> None:
        self.deleted_pools.append((endpoint, pool_uuid))

    async def refresh_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> HostPoolResult:
        return HostPoolResult(
            uuid=pool_uuid,
            name="pool-a",
            pool_type="dir",
            target_path="/pool-a",
            state="RUNNING",
            capacity_bytes=200 * (1 << 30),
            allocation_bytes=0,
            available_bytes=200 * (1 << 30),
        )

    async def list_pool_volumes(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> list[VolumeEntry]:
        return [
            VolumeEntry(
                name=name,
                path=f"/pool/{name}",
                volume_type="file",
                format="qcow2" if name.endswith(".qcow2") else "raw",
                capacity_bytes=len(payload),
                allocation_bytes=len(payload),
            )
            for (ep, p, name), payload in self.blobs.items()
            if ep == endpoint and p == pool_uuid
        ]

    async def upload_pool_volume_content(
        self,
        address: AgentAddress,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        buf = bytearray()
        async for chunk in chunks:
            buf.extend(chunk)
        raw = bytes(buf)
        digest = hashlib.sha256(raw).hexdigest()
        self.blobs[(address.endpoint, spec.pool_uuid, spec.volume_name)] = raw
        return VolumeUploadResult(
            volume=VolumeEntry(
                name=spec.volume_name,
                path=f"/pool/{spec.volume_name}",
                volume_type="file",
                format=spec.fmt,
                capacity_bytes=10 * (1 << 30) if spec.validate_image else len(raw),
                allocation_bytes=len(raw),
            ),
            sha256=digest,
            file_bytes=len(raw),
            virtual_bytes=10 * (1 << 30) if spec.validate_image else len(raw),
            source_format="qcow2" if spec.validate_image else spec.fmt,
        )

    async def open_pool_volume_stream(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, volume_name: str
    ) -> AsyncIterator[bytes]:
        payload = self.blobs[(endpoint, pool_uuid, volume_name)]

        async def _iter() -> AsyncIterator[bytes]:
            yield payload

        return _iter()

    async def clone_pool_volume(self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: Any) -> VolumeEntry:
        src_pool = spec.source_pool_uuid or pool_uuid
        payload = self.blobs[(endpoint, src_pool, spec.source_volume_name)]
        self.blobs[(endpoint, pool_uuid, spec.target_volume_name)] = payload
        return VolumeEntry(
            name=spec.target_volume_name,
            path=f"/pool/{spec.target_volume_name}",
            volume_type="file",
            format="qcow2",
            capacity_bytes=10 * (1 << 30),
            allocation_bytes=len(payload),
        )

    async def resize_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, spec: Any
    ) -> VolumeEntry:
        self.resized.append((pool_uuid, volume_name, spec.capacity_bytes))
        return VolumeEntry(
            name=volume_name,
            path=f"/pool/{volume_name}",
            volume_type="file",
            format="qcow2",
            capacity_bytes=spec.capacity_bytes,
            allocation_bytes=len(self.blobs[(address.endpoint, pool_uuid, volume_name)]),
        )

    async def delete_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, wipe: bool = False
    ) -> None:
        if wipe:
            self.wiped.append((pool_uuid, volume_name))
        self.blobs.pop((address.endpoint, pool_uuid, volume_name), None)

    async def pull_pool_volume_from_url(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: PoolUrlPullSpec
    ) -> VolumeUploadResult:
        payload = b"URL-PULLED:" + spec.source_url.encode()
        digest = spec.expected_sha256 or hashlib.sha256(payload).hexdigest()
        size = spec.expected_bytes or len(payload)
        self.blobs[(endpoint, pool_uuid, spec.volume_name)] = payload
        is_image = spec.media_kind == "image"
        return VolumeUploadResult(
            volume=VolumeEntry(
                name=spec.volume_name,
                path=f"/pool/{spec.volume_name}",
                volume_type="file",
                format="qcow2" if is_image else "raw",
                capacity_bytes=8 * (1 << 30) if is_image else size,
                allocation_bytes=size,
            ),
            sha256=digest,
            file_bytes=size,
            virtual_bytes=8 * (1 << 30) if is_image else 0,
            source_format="qcow2" if is_image else "raw",
        )

    async def import_ova_to_pool(
        self,
        address: AgentAddress,
        *,
        pool_uuid: UUID,
        stream: UploadStream[int],
        volume_name: str | None = None,
    ) -> AgentOvaImportResult:
        buf = bytearray()
        async for chunk in stream.chunks:
            buf.extend(chunk)
        raw = bytes(buf)
        assert len(raw) == stream.declared_bytes
        chosen_name = volume_name or "ova-imported.qcow2"
        digest = hashlib.sha256(raw).hexdigest()
        self.blobs[(address.endpoint, pool_uuid, chosen_name)] = raw
        return AgentOvaImportResult(
            vm_name="appliance-vm",
            vcpus=4,
            memory_mib=2048,
            disk_filename="disk.vmdk",
            upload=VolumeUploadResult(
                volume=VolumeEntry(
                    name=chosen_name,
                    path=f"/pool/{chosen_name}",
                    volume_type="file",
                    format="qcow2",
                    capacity_bytes=12 * (1 << 30),
                    allocation_bytes=len(raw),
                ),
                sha256=digest,
                file_bytes=len(raw),
                virtual_bytes=12 * (1 << 30),
                source_format="qcow2",
            ),
        )

    async def ensure_image(self, *args: object, **kwargs: object) -> None:
        return None

    async def ensure_image_stream(
        self,
        address: AgentAddress,
        *,
        sha256: str,
        size: int,
        chunks_factory: Callable[[], AsyncIterator[bytes]],
    ) -> None:
        buf = bytearray()
        async for chunk in chunks_factory():
            buf.extend(chunk)
        self.relayed.append((address.endpoint, sha256, len(buf)))

    async def command(self, endpoint: str, *, pin: bytes, request: CommandRequest) -> CommandResponse:
        self.commands.append(request)
        return CommandResponse(
            command_id=request.command_id,
            outcome=CommandOutcome.SUCCEEDED,
            stage="ok",
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def pool_world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    pool_a = await built.libvirt.define_pool(
        f"<pool type='dir'><name>pool-a</name><uuid>{POOL_A_UUID}</uuid><target><path>/pool-a</path></target></pool>"
    )
    pool_b = await built.libvirt.define_pool(
        f"<pool type='dir'><name>pool-b</name><uuid>{POOL_B_UUID}</uuid><target><path>/pool-b</path></target></pool>"
    )
    await built.libvirt.start_pool(pool_a)
    await built.libvirt.start_pool(pool_b)

    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(local.clock().timestamp() * 1000),
            "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN],
            "host": HOST,
            "hypervisor": {
                "kvm_supported": True,
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [
                    {
                        "uuid": str(built.guest),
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
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 500 * (1 << 30),
                        "allocation_bytes": 0,
                        "available_bytes": 500 * (1 << 30),
                        "target_path": "/pool-b",
                    },
                ],
            },
        }
    )
    await local.services.nodes.record_observation(built.node_id, obs)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


async def test_pool_backed_iso_image_and_volume_operations_without_backend_store(
    pool_world: World, tmp_path: Path
) -> None:
    pool_world.local.app.state.image_store = None
    stub = _FullPoolStubAgents(OvaStore(tmp_path / "ova"))
    pool_world.local.app.state.agents = stub
    headers = await _csrf(pool_world.local)

    status_res = await pool_world.local.browser.get("/api/v1/storage/image-storage")
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["configured"] is False
    assert status_body["pool_storage_ready"] is True

    iso_bytes = b"ISO9660-DIRECT-POOL-DATA" * 8
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    res_iso = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "debian-pool.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert res_iso.status_code == 202
    iso_id = res_iso.json()["id"]
    assert res_iso.json()["pool_uuid"] == str(POOL_A_UUID)

    up_iso = await pool_world.local.browser.put(
        f"{BASE}/storage/isos/{iso_id}/content",
        content=iso_bytes,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert up_iso.status_code == 200
    assert up_iso.json()["state"] == "READY"
    assert ("https://127.0.0.1:8443", POOL_A_UUID, "debian-pool.iso") in stub.blobs

    img_bytes = b"QCOW2-POOL-DISK-BYTES" * 16
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    res_img = await pool_world.local.browser.post(
        f"{BASE}/images",
        json={
            "name": "Ubuntu 24.04",
            "sha256": img_sha,
            "file_bytes": len(img_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert res_img.status_code == 202
    img_id = res_img.json()["id"]

    up_img = await pool_world.local.browser.put(
        f"{BASE}/images/{img_id}/content",
        content=img_bytes,
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert up_img.status_code == 200
    img_view = up_img.json()
    assert img_view["state"] == "READY"
    assert img_view["virtual_bytes"] == 10 * (1 << 30)
    assert ("https://127.0.0.1:8443", POOL_A_UUID, "Ubuntu-24.04.qcow2") in stub.blobs

    raw_up = await pool_world.local.browser.put(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_A_UUID}/volumes/raw-vol.img/content",
        content=b"DIRECT-VOL",
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert raw_up.status_code == 200

    dl = await pool_world.local.browser.get(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_A_UUID}/volumes/raw-vol.img/content"
    )
    assert dl.status_code == 200
    assert dl.content == b"DIRECT-VOL"

    cloned = await pool_world.local.browser.post(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_B_UUID}/volumes/clone",
        json={
            "source_pool_uuid": str(POOL_A_UUID),
            "source_volume_name": "Ubuntu-24.04.qcow2",
            "target_volume_name": "ubuntu-clone.qcow2",
        },
        headers=headers,
    )
    assert cloned.status_code == 201
    assert cloned.json()["name"] == "ubuntu-clone.qcow2"

    resized = await pool_world.local.browser.patch(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_B_UUID}/volumes/ubuntu-clone.qcow2",
        json={"capacity_gib": 30},
        headers=headers,
    )
    assert resized.status_code == 200
    assert stub.resized == [(POOL_B_UUID, "ubuntu-clone.qcow2", 30 * (1 << 30))]

    wiped = await pool_world.local.browser.delete(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_B_UUID}/volumes/ubuntu-clone.qcow2?wipe=true",
        headers=headers,
    )
    assert wiped.status_code == 204
    assert stub.wiped == [(POOL_B_UUID, "ubuntu-clone.qcow2")]

    del_iso = await pool_world.local.browser.delete(f"{BASE}/storage/isos/{iso_id}", headers=headers)
    assert del_iso.status_code == 204
    assert ("https://127.0.0.1:8443", POOL_A_UUID, "debian-pool.iso") not in stub.blobs

    del_img = await pool_world.local.browser.delete(f"{BASE}/images/{img_id}", headers=headers)
    assert del_img.status_code == 204
    assert ("https://127.0.0.1:8443", POOL_A_UUID, "Ubuntu-24.04.qcow2") not in stub.blobs


async def test_task_engine_relays_cross_host_pool_iso_and_skips_local_pool(pool_world: World, tmp_path: Path) -> None:
    stub = _FullPoolStubAgents(OvaStore(tmp_path / "ova"))
    iso_bytes = b"REMOTE-HOST-ISO-BYTES" * 4
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    await pool_world.local.post(f"{BASE}/vms", adopt_body(pool_world), key())
    await pool_world.engine.run_once()
    vm_id = UUID((await pool_world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])

    other_node = Node(
        cluster_id=DEFAULT_CLUSTER_ID, name="agent-2", endpoint="https://agent-2.test", certificate_sha256=b"2" * 32
    )
    async with pool_world.local.services.database.transaction() as session:
        session.add(other_node)
        src_node = await NodeRepository(session).get(pool_world.node_id)
        assert src_node is not None
        pool_img = ImageVersion(
            project_id=PROJECT,
            name="local-template",
            state=ImageState.READY.value,
            source_bytes=4096,
            source_sha256="f" * 64,
            sha256="f" * 64,
            file_bytes=4096,
            virtual_bytes=1 << 30,
            source_format="qcow2",
            node_id=other_node.id,
            pool_uuid=POOL_B_UUID,
            volume_name="local-template.qcow2",
        )
        session.add(pool_img)
        await session.flush()
        iso_entry = IsoImage(
            project_id=PROJECT,
            name="cross-host.iso",
            sha256=iso_sha,
            size_bytes=len(iso_bytes),
            artifact_path=None,
            node_id=pool_world.node_id,
            pool_uuid=POOL_A_UUID,
            volume_name="cross-host.iso",
            state="READY",
        )
        await IsoRepository(session).add_iso(iso_entry)
        stub.blobs[(src_node.endpoint, POOL_A_UUID, "cross-host.iso")] = iso_bytes
        iso_id = iso_entry.id
        img_id = pool_img.id

    now = pool_world.local.clock()
    deadline = now + COMMAND_DEADLINE

    req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.PROVISION,
        node_id=other_node.id,
        project_id=PROJECT,
        vm_id=vm_id,
        libvirt_uuid=pool_world.guest,
        generation=1,
        deadline_unix_ms=int(deadline.timestamp() * 1000),
        provision=ProvisionSpec(
            name="cross-vm",
            vcpus=2,
            memory_mib=1024,
            disk_gib=8,
            storage_pool_uuid=POOL_B_UUID,
            network_uuid=uuid4(),
            mac="52:54:00:11:22:33",
            image=ImageSource(
                sha256="f" * 64,
                file_bytes=4096,
                virtual_bytes=1 << 30,
                pool_uuid=POOL_B_UUID,
                volume_name="local-template.qcow2",
            ),
            iso=IsoSource(
                iso_id=iso_id,
                sha256=iso_sha,
                file_bytes=len(iso_bytes),
                pool_uuid=None,
                volume_name=None,
            ),
        ),
    )
    async with pool_world.local.services.database.transaction() as session:
        vm = await session.get(ManagedVm, vm_id)
        assert vm is not None
        vm.image_version_id = img_id
        session.add(
            OperationTask(
                project_id=vm.project_id,
                vm_id=vm.id,
                node_id=other_node.id,
                command_id=req.command_id,
                command=req.model_dump(mode="json"),
                kind=CommandKind.PROVISION.value,
                generation=vm.generation,
                status=TaskStatus.PENDING.value,
                next_attempt_at=now,
                deadline=deadline,
            )
        )

    engine = TaskEngine(
        pool_world.local.services.database,
        stub,
        TaskEngineOptions(pool_world.local.clock, interval=1.0, concurrency=4),
        store=None,
    )
    await engine.run_once()

    assert stub.relayed == [("https://agent-2.test", iso_sha, len(iso_bytes))]
    assert len(stub.commands) == 1


async def test_cluster_shared_nfs_pool_rollout_reconcile_zero_copy_and_delete(
    pool_world: World, tmp_path: Path
) -> None:
    pool_world.local.app.state.image_store = None
    stub = _FullPoolStubAgents(OvaStore(tmp_path / "ova"))
    pool_world.local.app.state.agents = stub
    headers = await _csrf(pool_world.local)

    node_b = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name="kvm2",
        endpoint="https://agent-2.test",
        certificate_sha256=b"2" * 32,
        capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN],
    )
    async with pool_world.local.services.database.transaction() as session:
        session.add(node_b)

    created = await pool_world.local.browser.post(
        "/api/v1/storage/pools",
        json={
            "cluster_id": str(DEFAULT_CLUSTER_ID),
            "shared": True,
            "name": "nfs-shared",
            "pool_type": "netfs",
            "target_path": "/mnt/nfs-shared",
            "source_host": "10.0.0.99",
            "source_path": "/exports/vms/",
            "nfs_version": "4.2",
        },
        headers=headers,
    )
    assert created.status_code == 201
    created_body = created.json()
    shared_uuid = UUID(created_body["libvirt_uuid"])
    assert created_body["shared"] is True
    assert created_body["shared_key"] == "netfs://10.0.0.99:2049/exports/vms"
    assert len(stub.defined_pools) == 2
    assert all(u == shared_uuid and ver == "4.2" for _, u, ver in stub.defined_pools)

    pools_resp = (await pool_world.local.browser.get("/api/v1/storage/pools")).json()["items"]
    shared_rows = [p for p in pools_resp if p["pool_uuid"] == str(shared_uuid)]
    assert len(shared_rows) == 2
    assert all(p["shared"] is True for p in shared_rows)

    iso_bytes = b"SHARED-NFS-ISO" * 4
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()
    res_iso = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "shared-nfs.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(shared_uuid),
        },
        headers=headers,
    )
    assert res_iso.status_code == 202
    iso_id = UUID(res_iso.json()["id"])
    assert (
        await pool_world.local.browser.put(
            f"{BASE}/storage/isos/{iso_id}/content",
            content=iso_bytes,
            headers={**headers, "content-type": "application/octet-stream"},
        )
    ).status_code == 200

    await pool_world.local.post(f"{BASE}/vms", adopt_body(pool_world), key())
    await pool_world.engine.run_once()
    vm_id = UUID((await pool_world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])
    now = pool_world.local.clock()
    deadline = now + COMMAND_DEADLINE
    req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.PROVISION,
        node_id=node_b.id,
        project_id=PROJECT,
        vm_id=vm_id,
        libvirt_uuid=pool_world.guest,
        generation=1,
        deadline_unix_ms=int(deadline.timestamp() * 1000),
        provision=ProvisionSpec(
            name="nfs-vm",
            vcpus=2,
            memory_mib=1024,
            disk_gib=8,
            storage_pool_uuid=shared_uuid,
            network_uuid=uuid4(),
            mac="52:54:00:aa:11:22",
            image=None,
            iso=IsoSource(
                iso_id=iso_id,
                sha256=iso_sha,
                file_bytes=len(iso_bytes),
                pool_uuid=shared_uuid,
                volume_name="shared-nfs.iso",
            ),
        ),
    )
    async with pool_world.local.services.database.transaction() as session:
        vm = await session.get(ManagedVm, vm_id)
        assert vm is not None
        session.add(
            OperationTask(
                project_id=vm.project_id,
                vm_id=vm.id,
                node_id=node_b.id,
                command_id=req.command_id,
                command=req.model_dump(mode="json"),
                kind=CommandKind.PROVISION.value,
                generation=vm.generation,
                status=TaskStatus.PENDING.value,
                next_attempt_at=now,
                deadline=deadline,
            )
        )

    engine = TaskEngine(
        pool_world.local.services.database,
        stub,
        TaskEngineOptions(pool_world.local.clock, interval=1.0, concurrency=4),
        store=None,
    )
    await engine.run_once()
    assert stub.relayed == []
    assert len(stub.commands) == 1

    node_c = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name="kvm3",
        endpoint="https://agent-3.test",
        certificate_sha256=b"3" * 32,
        capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN],
    )
    async with pool_world.local.services.database.transaction() as session:
        session.add(node_c)

    reconciled = await pool_world.local.browser.post(
        f"/api/v1/storage/clusters/{DEFAULT_CLUSTER_ID}/pools/reconcile", headers=headers
    )
    assert reconciled.status_code == 200
    rec_items = reconciled.json()
    assert len(rec_items) == 1 and rec_items[0]["node_id"] == str(node_c.id)

    deleted = await pool_world.local.browser.delete(
        f"/api/v1/storage/pools/{pool_world.node_id}/{shared_uuid}?all_nodes=true", headers=headers
    )
    assert deleted.status_code == 204
    assert len(stub.deleted_pools) == 3


async def test_url_pull_stateless_ova_and_linked_clone_without_image_store(pool_world: World, tmp_path: Path) -> None:
    pool_world.local.app.state.image_store = None
    stub = _FullPoolStubAgents(OvaStore(tmp_path / "ova"))
    pool_world.local.app.state.agents = stub
    headers = await _csrf(pool_world.local)

    img_pull = await pool_world.local.browser.post(
        f"{BASE}/images/pull-url",
        json={
            "name": "noble-cloud",
            "source_url": "https://cloud-images.example.test/noble-server-cloudimg-amd64.img",
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert img_pull.status_code == 201
    img_body = img_pull.json()
    assert img_body["state"] == "READY"
    assert img_body["storage_kind"] == "libvirt_pool"
    assert img_body["pool_uuid"] == str(POOL_A_UUID)
    assert img_body["volume_name"] == "noble-cloud.qcow2"

    iso_pull = await pool_world.local.browser.post(
        f"{BASE}/storage/isos/pull-url",
        json={
            "name": "debian-12-netinst.iso",
            "source_url": "https://cdimage.example.test/debian-12.iso",
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert iso_pull.status_code == 201
    iso_body = iso_pull.json()
    assert iso_body["state"] == "READY"
    assert iso_body["storage_kind"] == "libvirt_pool"
    assert iso_body["volume_name"] == "debian-12-netinst.iso"

    vol_pull = await pool_world.local.browser.post(
        f"/api/v1/storage/pools/{pool_world.node_id}/{POOL_A_UUID}/volumes/pull",
        json={
            "source_url": "https://mirror.example.test/rescue.iso",
            "volume_name": "rescue.iso",
            "media_kind": "iso",
        },
        headers=headers,
    )
    assert vol_pull.status_code == 201
    assert vol_pull.json()["volume"]["name"] == "rescue.iso"

    lib_res = await pool_world.local.browser.post(
        f"{BASE}/content-libraries",
        json={"name": "upstream-images", "library_type": "local"},
        headers=headers,
    )
    assert lib_res.status_code == 201
    lib_id = lib_res.json()["id"]

    item_sha = "c" * 64
    item_res = await pool_world.local.browser.post(
        f"{BASE}/content-libraries/{lib_id}/items",
        json={
            "name": "alpine-3.21",
            "item_type": "qcow2",
            "version": "1.0.0",
            "os_family": "linux",
            "sha256": item_sha,
            "file_bytes": 1024,
            "virtual_bytes": 4 * (1 << 30),
            "source_url": "https://dl-cdn.example.test/alpine.qcow2",
        },
        headers=headers,
    )
    assert item_res.status_code == 201
    item_id = item_res.json()["id"]

    imported_item = await pool_world.local.browser.post(
        f"{BASE}/content-libraries/{lib_id}/items/{item_id}/import",
        json={
            "download_from_source": True,
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert imported_item.status_code == 201
    imp_body = imported_item.json()
    assert imp_body["verified_download"] is True
    assert imp_body["target_kind"] == "image"

    ova_payload = b"SYNTHETIC-OVA-STREAM" * 10
    ova_res = await pool_world.local.browser.post(
        f"{BASE}/storage/ova/import",
        params={"node_id": str(pool_world.node_id), "pool_uuid": str(POOL_A_UUID)},
        content=ova_payload,
        headers={
            **headers,
            "content-type": "application/octet-stream",
            "content-length": str(len(ova_payload)),
        },
    )
    assert ova_res.status_code == 201
    ova_body = ova_res.json()
    assert ova_body["image_state"] == "READY"
    assert ova_body["name"] == "appliance-vm-template"

    net_id = uuid4()
    mem_obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(pool_world.local.clock().timestamp() * 1000) + 1000,
            "capabilities": [
                CAPABILITY_PROVISIONING,
                CAPABILITY_IMAGES,
                CAPABILITY_VM_ACTIONS,
                CAPABILITY_CONFIGURE,
                CAPABILITY_STORAGE_ADMIN,
            ],
            "host": {**HOST, "memory_total_bytes": 32 << 30, "memory_available_bytes": 16 << 30},
            "hypervisor": {
                "kvm_supported": True,
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [],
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
                    }
                ],
            },
        }
    )
    await pool_world.local.services.nodes.record_observation(pool_world.node_id, mem_obs)

    async with pool_world.local.services.database.transaction() as session:
        pool_row = (
            await session.execute(StoragePool.__table__.select().where(StoragePool.pool_uuid == POOL_A_UUID))
        ).fetchone()
        assert pool_row is not None
        pool_id = pool_row.id
        session.add(
            Network(
                id=net_id,
                node_id=pool_world.node_id,
                network_uuid=net_id,
                name="br-pool",
                active=True,
                first_seen_at=pool_world.local.clock(),
            )
        )

    vm_res = await pool_world.local.browser.post(
        f"{BASE}/provision",
        json={
            "name": "linked-cow-vm",
            "template_id": ova_body["template_id"],
            "storage_pool_id": str(pool_id),
            "network_id": str(net_id),
            "linked_clone": True,
        },
        headers={**headers, **key()},
    )
    assert vm_res.status_code == 202, vm_res.text
    vm_id = UUID(vm_res.json()["vm_id"])

    async with pool_world.local.services.database.transaction() as session:
        task_rows = (
            await session.execute(OperationTask.__table__.select().where(OperationTask.vm_id == vm_id))
        ).fetchall()
        assert len(task_rows) == 1
        cmd = dict(task_rows[0].command)
        assert cmd["provision"]["linked_clone"] is True
        assert cmd["provision"]["image"]["pool_uuid"] == str(POOL_A_UUID)


async def test_delete_stuck_uploading_iso_and_failed_upload_state(pool_world: World, tmp_path: Path) -> None:
    stub = _FullPoolStubAgents(OvaStore(tmp_path / "ova"))
    pool_world.local.app.state.agents = stub
    headers = await _csrf(pool_world.local)

    iso_bytes = b"STUCK-ISO-BYTES" * 4
    iso_sha = hashlib.sha256(iso_bytes).hexdigest()

    # 1. Reserved pool-backed ISO without uploading content stays UPLOADING; deleting it removes it cleanly
    #    even if the agent reports 404 or an agent/pool error.
    res_uploading = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "never-uploaded.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert res_uploading.status_code == 202
    uploading_id = res_uploading.json()["id"]

    async def fail_with_404(*_args: object, **_kwargs: object) -> None:
        raise AgentError("agent request failed: HTTPStatusError: Client error '404 Not Found'")

    async def fail_with_500(*_args: object, **_kwargs: object) -> None:
        raise AgentError("agent request failed: HTTPStatusError: Server error '500 Internal Server Error'")

    original_delete = stub.delete_pool_volume
    stub.delete_pool_volume = fail_with_404  # type: ignore[method-assign]
    del_404 = await pool_world.local.browser.delete(f"{BASE}/storage/isos/{uploading_id}", headers=headers)
    assert del_404.status_code == 204

    res_uploading_2 = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "stuck-with-500.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert res_uploading_2.status_code == 202
    stuck_id = res_uploading_2.json()["id"]
    stub.delete_pool_volume = fail_with_500  # type: ignore[method-assign]
    del_500 = await pool_world.local.browser.delete(f"{BASE}/storage/isos/{stuck_id}", headers=headers)
    assert del_500.status_code == 204

    # 2. Failed upload (mismatched Content-Length) persists FAILED state and can be deleted cleanly.
    res_fail = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "bad-upload.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    assert res_fail.status_code == 202
    fail_id = res_fail.json()["id"]
    bad_put = await pool_world.local.browser.put(
        f"{BASE}/storage/isos/{fail_id}/content",
        content=b"short",
        headers={**headers, "content-type": "application/octet-stream"},
    )
    assert bad_put.status_code == 422
    isos_list = (await pool_world.local.browser.get(f"{BASE}/storage/isos")).json()
    assert next(item for item in isos_list if item["id"] == fail_id)["state"] == "FAILED"
    assert (await pool_world.local.browser.delete(f"{BASE}/storage/isos/{fail_id}", headers=headers)).status_code == 204

    # 3. READY ISO still refuses deletion (422) when agent fails with non-404 error.
    res_ready = await pool_world.local.browser.post(
        f"{BASE}/storage/isos",
        json={
            "name": "ready.iso",
            "sha256": iso_sha,
            "size_bytes": len(iso_bytes),
            "node_id": str(pool_world.node_id),
            "pool_uuid": str(POOL_A_UUID),
        },
        headers=headers,
    )
    ready_id = res_ready.json()["id"]
    assert (
        await pool_world.local.browser.put(
            f"{BASE}/storage/isos/{ready_id}/content",
            content=iso_bytes,
            headers={**headers, "content-type": "application/octet-stream"},
        )
    ).status_code == 200
    refused = await pool_world.local.browser.delete(f"{BASE}/storage/isos/{ready_id}", headers=headers)
    assert refused.status_code == 422
    stub.delete_pool_volume = original_delete  # type: ignore[method-assign]
    assert (
        await pool_world.local.browser.delete(f"{BASE}/storage/isos/{ready_id}", headers=headers)
    ).status_code == 204
