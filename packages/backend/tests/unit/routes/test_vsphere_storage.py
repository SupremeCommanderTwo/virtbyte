"""
Tests for vSphere storage features: Datastore Clusters, SDRS evaluation/apply,
policy compliance, source discovery, live Storage vMotion, per-disk QoS, and TRIM reclamation.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume
from sqlalchemy import update

from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_backend.domain.sdrs import (
    AffinityRuleFact,
    DiskPlacement,
    PoolMetrics,
    PoolPlacementConstraints,
    cluster_imbalance_pct,
    evaluate_disk_compliance,
    pick_best_pool_in_datastore_cluster,
    pool_utilization_pct,
)
from virtbyte_backend.domain.sdrs_planner import SdrsOptions, recommend_sdrs_moves
from virtbyte_backend.domain.storage_compliance import DiskComplianceFacts, PolicyComplianceFacts
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import ManagedVm, VirtualDisk
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.storage_ops import DatastoreClusterService, StorageOpsService
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.commands import HardwareProfile
from virtbyte_contracts.observation import NodeObservation
from virtbyte_contracts.storage import (
    DiskIoTuneResult,
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    HostPoolResult,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
    VolumeCreateSpec,
    VolumeEntry,
)

BASE = f"/api/v1/projects/{PROJECT}"
POOL_A_UUID = UUID("44444444-4444-4444-4444-444444444444")
POOL_B_UUID = UUID("66666666-6666-6666-6666-666666666666")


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


class _StubAdvancedStorageAgents:
    def __init__(self, ova_store: OvaStore) -> None:
        self.ova_store = ova_store
        self.io_tunes: list[DiskIoTuneSpec] = []
        self.reclaims: list[DiskReclaimSpec] = []

    async def define_storage_pool(self, endpoint: str, *, pin: bytes, spec: StoragePoolCreateSpec) -> HostPoolResult:
        return HostPoolResult(
            uuid=POOL_B_UUID,
            name=spec.name,
            pool_type=spec.pool_type,
            target_path=spec.target_path,
            state="RUNNING",
            capacity_bytes=100 * (1 << 30),
            allocation_bytes=0,
            available_bytes=100 * (1 << 30),
        )

    async def refresh_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> HostPoolResult:
        return HostPoolResult(
            uuid=pool_uuid,
            name="pool-b",
            pool_type="netfs",
            target_path="/mnt/pool-b",
            state="RUNNING",
            capacity_bytes=100 * (1 << 30),
            allocation_bytes=0,
            available_bytes=100 * (1 << 30),
        )

    async def delete_storage_pool(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> None:
        return None

    async def list_pool_volumes(self, endpoint: str, *, pin: bytes, pool_uuid: UUID) -> list[VolumeEntry]:
        return []

    async def create_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCreateSpec
    ) -> VolumeEntry:
        return VolumeEntry(
            name=spec.name,
            path=f"/mnt/pool-b/{spec.name}",
            volume_type="file",
            format=spec.format,
            capacity_bytes=spec.capacity_bytes,
            allocation_bytes=0,
        )

    async def delete_pool_volume(self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str) -> None:
        return None

    async def read_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> bytes:
        return self.ova_store.archive_path(export_id).read_bytes()

    async def delete_ova_export(self, endpoint: str, *, pin: bytes, export_id: UUID) -> None:
        self.ova_store.delete_export(export_id)

    async def discover_storage_sources(
        self, endpoint: str, *, pin: bytes, spec: StorageSourceDiscoverSpec
    ) -> list[StorageSourceEntry]:
        return [
            StorageSourceEntry(
                pool_type=spec.pool_type,
                source_host=spec.source_host or "10.0.0.10",
                source_path="/exports/tier1",
                summary="/exports/tier1",
            )
        ]

    async def apply_disk_io_tune(self, endpoint: str, *, pin: bytes, spec: DiskIoTuneSpec) -> DiskIoTuneResult:
        self.io_tunes.append(spec)
        return DiskIoTuneResult(
            device_target=spec.device_target,
            read_iops_sec=spec.read_iops_sec,
            write_iops_sec=spec.write_iops_sec,
            read_bytes_sec=spec.read_bytes_sec,
            write_bytes_sec=spec.write_bytes_sec,
            applied_live=spec.live,
        )

    async def reclaim_disk_filesystems(self, endpoint: str, *, pin: bytes, spec: DiskReclaimSpec) -> DiskReclaimResult:
        self.reclaims.append(spec)
        return DiskReclaimResult(
            libvirt_uuid=spec.libvirt_uuid,
            mount_point=spec.mount_point,
            trimmed=True,
            detail="Filesystem TRIM/UNMAP executed on guest",
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


def test_sdrs_domain_planner_and_compliance() -> None:
    """
    Verify pure SDRS utilization math, maintenance evacuation, anti-affinity, and policy compliance.
    """
    node_id = uuid4()
    p1 = PoolMetrics(uuid4(), node_id, "nvme-1", "dir", 100 << 30, 12 << 30, 0, maintenance_mode=False)
    p2 = PoolMetrics(uuid4(), node_id, "nvme-2", "netfs", 100 << 30, 88 << 30, 0, maintenance_mode=False)

    assert pool_utilization_pct(p1.capacity_bytes, p1.available_bytes) == 88.0
    assert cluster_imbalance_pct([p1, p2]) == 76.0
    best = pick_best_pool_in_datastore_cluster([p1, p2], 10 << 30, PoolPlacementConstraints(node_id=node_id))
    assert best is not None and best.pool_id == p2.pool_id

    vm1, vm2 = uuid4(), uuid4()
    d1 = DiskPlacement(uuid4(), vm1, node_id, p1.pool_id, 10 << 30, "v1.qcow2")
    d2 = DiskPlacement(uuid4(), vm2, node_id, p1.pool_id, 10 << 30, "v2.qcow2")

    moves = recommend_sdrs_moves(
        [p1, p2],
        [d1, d2],
        [AffinityRuleFact("vm_anti_affinity", (vm1, vm2))],
        SdrsOptions(utilization_threshold_pct=80, max_imbalance_pct=15),
    )
    assert len(moves) >= 1 and moves[0].target_pool_id == p2.pool_id

    p1_maint = PoolMetrics(p1.pool_id, node_id, "nvme-1", "dir", 100 << 30, 50 << 30, 0, maintenance_mode=True)
    maint_moves = recommend_sdrs_moves([p1_maint, p2], [d1], [])
    assert len(maint_moves) == 1 and maint_moves[0].reason == "Datastore maintenance evacuation"

    drift = evaluate_disk_compliance(
        DiskComplianceFacts(d1.disk_id, vm1, p1.pool_id, "dir", 1000, 1500),
        PolicyComplianceFacts(uuid4(), "san-only", ["netfs", "iscsi"], 3000, 1500),
    )
    assert not drift.compliant and len(drift.reasons) == 2


async def test_vsphere_storage_clusters_sdrs_compliance_live_move_and_qos(world: World, tmp_path: Path) -> None:
    """
    Verify datastore clusters, SDRS evaluate/apply, policy compliance, QoS, TRIM, discovery,
    and live Storage vMotion on a running VM.
    """
    stub = _StubAdvancedStorageAgents(OvaStore(tmp_path / "ova"))
    world.local.app.state.agents = stub

    pool_a = await world.libvirt.define_pool(
        f"<pool type='dir'><name>pool-a</name><uuid>{POOL_A_UUID}</uuid><target><path>/pool-a</path></target></pool>"
    )
    pool_b = await world.libvirt.define_pool(
        f"<pool type='netfs'><name>pool-b</name><uuid>{POOL_B_UUID}</uuid>"
        "<source><host name='10.0.0.10'/><dir path='/nfs'/><format type='nfs'/></source>"
        "<target><path>/mnt/pool-b</path></target></pool>"
    )
    net = await world.libvirt.define_network(
        "<network><name>default</name><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await world.libvirt.start_pool(pool_a)
    await world.libvirt.start_pool(pool_b)
    await world.libvirt.start_network(net)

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
                        "state": "running",
                        "vcpus": 2,
                        "memory_bytes": 512 << 20,
                    }
                ],
                "storage_pools": [
                    {
                        "uuid": str(POOL_A_UUID),
                        "name": "pool-a",
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 100 << 30,
                        "allocation_bytes": 85 << 30,
                        "available_bytes": 15 << 30,
                        "target_path": "/pool-a",
                    },
                    {
                        "uuid": str(POOL_B_UUID),
                        "name": "pool-b",
                        "type": "netfs",
                        "state": "running",
                        "capacity_bytes": 100 << 30,
                        "allocation_bytes": 5 << 30,
                        "available_bytes": 95 << 30,
                        "target_path": "/mnt/pool-b",
                    },
                ],
            },
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, obs)

    token = (await world.local.browser.get("/auth/session")).json()["csrf_token"]
    headers = {"x-csrf-token": token, "origin": ORIGIN}

    # 1) Storage target discovery
    disc = await world.local.browser.post(
        "/api/v1/storage/sources/discover",
        json={"node_id": str(world.node_id), "pool_type": "netfs", "source_host": "10.0.0.10"},
        headers=headers,
    )
    assert disc.status_code == 200 and disc.json()[0]["source_path"] == "/exports/tier1"

    # 2) Policy creation, adoption, disk QoS, compliance drift -> remediation, TRIM reclamation
    pol_resp = await world.local.browser.post(
        "/api/v1/storage/policies",
        json={"name": "tier1-netfs", "pool_types": ["netfs"], "read_iops_sec": 3000, "write_iops_sec": 1500},
        headers=headers,
    )
    assert pol_resp.status_code == 201
    pol_id = pol_resp.json()["id"]

    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm: dict[str, Any] = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm["id"])
    root_vol = f"virtbyte-{vm_id}-root.qcow2"

    pools_resp = (await world.local.browser.get("/api/v1/storage/pools")).json()["items"]
    pool_a_id = UUID(next(p["id"] for p in pools_resp if p["pool_uuid"] == str(POOL_A_UUID)))
    pool_b_id = UUID(next(p["id"] for p in pools_resp if p["pool_uuid"] == str(POOL_B_UUID)))

    async with world.local.services.database.transaction() as session:
        await session.execute(update(ManagedVm).where(ManagedVm.id == vm_id).values(origin="provisioned"))
        disk = VirtualDisk(
            project_id=PROJECT,
            vm_id=vm_id,
            pool_id=pool_a_id,
            volume_name=root_vol,
            role="root",
            slot=0,
            capacity_bytes=1 << 20,
            storage_policy_id=UUID(pol_id),
            state="READY",
        )
        session.add(disk)
        await session.flush()
        disk_id = disk.id

    comp_drift = await world.local.browser.get(f"/api/v1/storage/policies/compliance?project_id={PROJECT}")
    assert comp_drift.status_code == 200 and comp_drift.json()["drifted_count"] == 1

    qos = await world.local.browser.put(
        f"{BASE}/vms/{vm_id}/disks/{disk_id}/qos",
        json={"storage_policy_id": pol_id, "read_iops_sec": 3000, "write_iops_sec": 1500},
        headers=headers,
    )
    assert qos.status_code == 200 and qos.json()["read_iops_sec"] == 3000 and len(stub.io_tunes) == 1

    reclaim = await world.local.browser.post(
        f"{BASE}/vms/{vm_id}/disks/{disk_id}/reclaim",
        json={"mount_point": "/"},
        headers=headers,
    )
    assert reclaim.status_code == 200 and reclaim.json()["trimmed"] is True and len(stub.reclaims) == 1

    # 3) Datastore cluster + members + SDRS evaluate + apply (executes live Storage vMotion!)
    dc_resp = await world.local.browser.post(
        "/api/v1/storage/datastore-clusters",
        json={
            "name": "prod-sdrs",
            "sdrs_mode": "manual",
            "space_utilization_threshold_pct": 80,
            "max_imbalance_pct": 10,
        },
        headers=headers,
    )
    assert dc_resp.status_code == 201
    dc_id = dc_resp.json()["id"]

    await world.local.browser.put(
        f"/api/v1/storage/datastore-clusters/{dc_id}/members",
        json={"pool_id": str(pool_a_id), "maintenance_mode": True},
        headers=headers,
    )
    await world.local.browser.put(
        f"/api/v1/storage/datastore-clusters/{dc_id}/members",
        json={"pool_id": str(pool_b_id), "maintenance_mode": False},
        headers=headers,
    )

    eval_resp = await world.local.browser.post(
        f"/api/v1/storage/datastore-clusters/{dc_id}/sdrs/evaluate", headers=headers
    )
    assert eval_resp.status_code == 200 and eval_resp.json()["generated"] == 1
    rec_id = eval_resp.json()["recommendations"][0]["id"]

    volumes_mem: dict[tuple[str, str], bytes] = {(str(POOL_A_UUID), root_vol): b"VM-LIVE-DATA" * 8}

    async def fake_dl(pool: object, volume: object, *_a: object, **_k: object) -> _MemReadStream:
        return _MemReadStream(volumes_mem[(str(pool), str(volume))])

    async def fake_ul(pool: object, volume: object, *_a: object, **_k: object) -> _MemWriteStream:
        return _MemWriteStream(volumes_mem, str(pool), str(volume))

    async def fake_vol_path(pool: object, volume: object) -> str:
        prefix = "/pool-a" if str(pool) == str(POOL_A_UUID) else "/mnt/pool-b"
        return f"{prefix}/{volume}"

    world.libvirt.download_pool_volume = fake_dl  # type: ignore[assignment]
    world.libvirt.upload_pool_volume = fake_ul  # type: ignore[assignment]
    world.libvirt.get_pool_volume_path = fake_vol_path  # type: ignore[method-assign]
    await world.libvirt.create_pool_volume(
        POOL_A_UUID, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 20))
    )
    dom = await world.libvirt.define_domain(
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
    await world.libvirt.start_domain(dom)

    lifecycle = Lifecycle(
        world.libvirt,
        LifecyclePolicy(
            frozenset({POOL_A_UUID, POOL_B_UUID}),
            LifecyclePermissions(allow_delete=False, allow_cleanup=False),
            networks=frozenset({UUID(str(net.uuid))}),
        ),
        journal=world.journal,
    )
    world.agents.executor = CommandExecutor(
        world.libvirt, world.journal, CommandPolicy(world.node_id), GuestHandlers(lifecycle=lifecycle)
    )
    world.engine = TaskEngine(
        world.local.services.database,
        world.agents,
        TaskEngineOptions(world.local.clock, interval=1, concurrency=4, jitter=lambda: 1.0),
    )

    applied = await world.local.browser.post(
        f"/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations/{rec_id}/apply",
        headers=headers,
    )
    assert applied.status_code == 200 and applied.json()["status"] == "APPLIED"
    task_id = applied.json()["task_id"]

    await world.engine.run_once()
    task_view = (await world.local.browser.get(f"{BASE}/tasks/{task_id}")).json()
    assert task_view["status"] == "SUCCEEDED", task_view
    disks_after = (await world.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert disks_after[0]["pool_id"] == str(pool_b_id)

    # Compliance is now 100% COMPLIANT (on netfs pool-b with matching 3000/1500 IOPS!)
    comp_ok = await world.local.browser.get(f"/api/v1/storage/policies/compliance?project_id={PROJECT}")
    assert comp_ok.status_code == 200 and comp_ok.json()["compliant_count"] == 1
    assert comp_ok.json()["drifted_count"] == 0

    # 4) Direct Live Storage vMotion endpoint moves disk back to pool-a while running
    vm_after_sdrs = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    live_back = await world.local.post(
        f"{BASE}/vms/{vm_id}/disks/{disk_id}/live-move",
        {"target_pool_id": str(pool_a_id), "expected_generation": vm_after_sdrs["generation"]},
        key(),
    )
    assert live_back.status_code == 202
    await world.engine.run_once()
    disks_returned = (await world.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert disks_returned[0]["pool_id"] == str(pool_a_id)


async def test_sdrs_apply_all_and_automated_background_ticks(world: World) -> None:
    await world.libvirt.define_pool(
        f"<pool type='dir'><name>pool-a</name><uuid>{POOL_A_UUID}</uuid><target><path>/pool-a</path></target></pool>"
    )
    await world.libvirt.define_pool(
        f"<pool type='netfs'><name>pool-b</name><uuid>{POOL_B_UUID}</uuid><target><path>/pool-b</path></target></pool>"
    )
    net = await world.libvirt.define_network(
        "<network><name>default</name><uuid>33333333-3333-3333-3333-333333333333</uuid>"
        "<forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await world.libvirt.start_pool(POOL_A_UUID)
    await world.libvirt.start_pool(POOL_B_UUID)
    await world.libvirt.start_network(net)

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
                        "state": "running",
                        "vcpus": 2,
                        "memory_bytes": 512 << 20,
                    }
                ],
                "storage_pools": [
                    {
                        "uuid": str(POOL_A_UUID),
                        "name": "pool-a",
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 100 << 30,
                        "allocation_bytes": 88 << 30,
                        "available_bytes": 12 << 30,
                        "target_path": "/pool-a",
                    },
                    {
                        "uuid": str(POOL_B_UUID),
                        "name": "pool-b",
                        "type": "netfs",
                        "state": "running",
                        "capacity_bytes": 100 << 30,
                        "allocation_bytes": 10 << 30,
                        "available_bytes": 90 << 30,
                        "target_path": "/pool-b",
                    },
                ],
            },
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, obs)
    pools = (await world.local.browser.get(f"/api/v1/storage/pools?node_id={world.node_id}")).json()["items"]
    by_name = {p["name"]: p["id"] for p in pools}
    token = (await world.local.browser.get("/auth/session")).json()["csrf_token"]
    headers = {"x-csrf-token": token, "origin": ORIGIN}

    # Create a datastore cluster with automated SDRS mode
    dc = (
        await world.local.browser.post(
            "/api/v1/storage/datastore-clusters",
            headers=headers,
            json={"name": "auto-tier", "sdrs_enabled": True, "sdrs_mode": "automated", "max_imbalance_pct": 10},
        )
    ).json()
    dc_id = dc["id"]
    assert (
        await world.local.browser.put(
            f"/api/v1/storage/datastore-clusters/{dc_id}/members",
            headers=headers,
            json={"pool_id": by_name["pool-a"], "maintenance_mode": False, "weight": 100},
        )
    ).status_code == 200
    assert (
        await world.local.browser.put(
            f"/api/v1/storage/datastore-clusters/{dc_id}/members",
            headers=headers,
            json={"pool_id": by_name["pool-b"], "maintenance_mode": False, "weight": 100},
        )
    ).status_code == 200

    # Adopt VM and attach a READY root disk onto pool-a while pool-a is 88% full and pool-b is 10% full
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    assert await world.engine.run_once()
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])
    disk_id = uuid4()
    async with world.local.services.database.transaction() as session:
        await session.execute(update(ManagedVm).where(ManagedVm.id == vm_id).values(origin="provisioned", adopted=True))
        session.add(
            VirtualDisk(
                id=disk_id,
                project_id=PROJECT,
                vm_id=vm_id,
                pool_id=UUID(by_name["pool-a"]),
                volume_name=f"virtbyte-{vm_id}-root.qcow2",
                role="root",
                slot=0,
                capacity_bytes=10 << 30,
                state="READY",
            )
        )

    # Background tick auto-evaluates, auto-applies move, and triggers on_dispatched callback
    woken = 0

    def on_dispatched() -> None:
        nonlocal woken
        woken += 1

    async with world.local.services.database.transaction() as session:
        admission = Admission(session, world.local.app.state.policy, world.local.clock)
        compute = ComputeService(session, admission, world.local.app.state.policy, world.local.clock)
        provisioning = ProvisioningService(
            session, admission, PlacementPolicy(world.local.app.state.policy, False), world.local.clock
        )
        management = ManagementService(session, admission, compute, provisioning, world.local.clock)
        storage_ops = StorageOpsService(
            session, admission, management, StorageRuntime(world.local.clock, agents=None, store=None)
        )
        applied_count = await DatastoreClusterService(session, storage_ops, world.local.clock).run_background_ticks(
            on_dispatched=on_dispatched
        )

    assert applied_count == 1
    assert woken == 1
    recs = (await world.local.browser.get(f"/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations")).json()
    assert len(recs) == 1 and recs[0]["status"] == "APPLIED"

    # Explicit apply-all endpoint returns 200 idempotently when already applied
    apply_all = await world.local.browser.post(
        f"/api/v1/storage/datastore-clusters/{dc_id}/sdrs/apply-all",
        headers=headers,
    )
    assert apply_all.status_code == 200 and apply_all.json()[0]["status"] == "APPLIED"
