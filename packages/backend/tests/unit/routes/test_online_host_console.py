"""
Backend route & TaskEngine module tests for Slices 19 (online ops), 25 (host lifecycle), and 26 (serial/SPICE console).
"""

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from compute_support import HOST, PROJECT, LoopbackAgents, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume
from sqlalchemy import select

from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_backend.models import ManagedVm, Network, NetworkPort, StoragePool, VirtualDisk
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_CONSOLE_SERIAL,
    CAPABILITY_CONSOLE_SPICE,
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_SNAPSHOT,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import HardwareProfile
from virtbyte_contracts.console import CAPABILITY_CONSOLE
from virtbyte_contracts.host_lifecycle import (
    HostEvacuateRequest,
    HostEvacuateResult,
    HostPatchApplySpec,
    HostPatchInfo,
    HostPatchResult,
)
from virtbyte_contracts.observation import NodeObservation

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
POOL_UUID = UUID("77777777-7777-7777-7777-777777777777")
NET_UUID = UUID("88888888-8888-8888-8888-888888888888")


class _StubHostAgents(LoopbackAgents):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.evacuate_calls: list[HostEvacuateRequest] = []
        self.patch_apply_calls: list[HostPatchApplySpec] = []

    async def evacuate_host(self, endpoint: str, *, pin: bytes, spec: HostEvacuateRequest) -> HostEvacuateResult:
        self.evacuate_calls.append(spec)
        return HostEvacuateResult(drained_vms=[], remaining_running=[], maintenance_ready=True)

    async def get_host_patches(self, endpoint: str, *, pin: bytes) -> HostPatchInfo:
        return HostPatchInfo(
            kernel_release="6.12.0-kvm",
            driver="QEMU",
            libvirt_version=10010000,
            hypervisor_version=9001000,
            reboot_required=True,
        )

    async def apply_host_patches(self, endpoint: str, *, pin: bytes, spec: HostPatchApplySpec) -> HostPatchResult:
        self.patch_apply_calls.append(spec)
        return HostPatchResult(
            stage=spec.stage,
            status="staged",
            kernel_release="6.12.0-kvm",
            libvirt_version=10010000,
            hypervisor_version=9001000,
            reboot_required=True,
            message=f"stage {spec.stage} ok",
        )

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


async def _report_full_caps(world: World, *, running: bool = True) -> None:
    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(time.time() * 1000),
            "capabilities": [
                CAPABILITY_VM_ACTIONS,
                CAPABILITY_CONFIGURE,
                CAPABILITY_SNAPSHOT,
                CAPABILITY_ONLINE_OPS,
                CAPABILITY_HOST_LIFECYCLE,
                CAPABILITY_CONSOLE,
                CAPABILITY_CONSOLE_SPICE,
                CAPABILITY_CONSOLE_SERIAL,
            ],
            "host": {**HOST, "memory_total_bytes": 16 * (1 << 30), "memory_available_bytes": 12 * (1 << 30)},
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 10010000,
                "hypervisor_version": 9001000,
                "vms": [
                    {
                        "uuid": str(world.guest),
                        "name": "web",
                        "state": "running" if running else "stopped",
                        "vcpus": 2,
                        "memory_bytes": 512 * (1 << 20),
                    }
                ],
                "storage_pools": [
                    {
                        "uuid": str(POOL_UUID),
                        "name": "default",
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 200 * (1 << 30),
                        "allocation_bytes": 0,
                        "available_bytes": 200 * (1 << 30),
                        "target_path": "/pool",
                    }
                ],
                "networks": [
                    {
                        "uuid": str(NET_UUID),
                        "name": "default",
                        "active": True,
                        "bridge": "virbr0",
                        "forward_mode": "nat",
                    }
                ],
            },
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, obs)


async def test_online_ops_live_snapshots_console_protocols_and_host_lifecycle(world: World) -> None:
    await world.libvirt.define_pool(
        f"<pool type='dir'><name>default</name><uuid>{POOL_UUID}</uuid><target><path>/pool</path></target></pool>"
    )
    net = await world.libvirt.define_network(
        f"<network><name>default</name><uuid>{NET_UUID}</uuid><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await world.libvirt.start_pool(POOL_UUID)
    await world.libvirt.start_network(net)

    await _report_full_caps(world, running=False)
    headers = await _csrf(world.local)

    # Adopt the VM first
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm: Json = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm["id"])
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    await world.libvirt.create_pool_volume(
        POOL_UUID, Volume(type="file", name=root_vol, capacity=Capacity(value=2 << 30))
    )

    # Give the adopted VM a root disk + primary NIC in DB for full online ops
    from virtbyte_backend.repositories.storage import StorageRepository

    async with world.local.services.database.transaction() as session:
        repo = StorageRepository(session)
        vm_row = await session.get(ManagedVm, vm_id)
        assert vm_row is not None
        vm_row.origin = "provisioned"
        pools = await session.scalars(select(StoragePool))
        nets = await session.scalars(select(Network))
        pool_row = next(iter(pools))
        net_row = next(iter(nets))

        repo.add_disks(
            [
                VirtualDisk(
                    project_id=PROJECT,
                    vm_id=vm_id,
                    origin_vm_id=vm_id,
                    pool_id=pool_row.id,
                    volume_name=root_vol,
                    role="root",
                    slot=0,
                    capacity_bytes=2 << 30,
                    state="READY",
                )
            ]
        )
        repo.add_ports(
            [NetworkPort(project_id=PROJECT, vm_id=vm_id, network_id=net_row.id, slot=0, mac="52:54:00:01:02:03")]
        )

    world.agents.executor = CommandExecutor(
        world.libvirt,
        world.journal,
        CommandPolicy(world.node_id, shutdown_wait=0.05, poll=0.01),
        GuestHandlers(
            lifecycle=Lifecycle(
                world.libvirt,
                LifecyclePolicy(
                    frozenset({POOL_UUID}),
                    LifecyclePermissions(
                        allow_delete=False, allow_cleanup=False, allow_snapshots=True, allow_online_ops=True
                    ),
                    networks=frozenset({NET_UUID}),
                ),
            )
        ),
    )

    # Re-define guest cleanly & report as running
    await world.libvirt.define_domain(
        build_domain(
            Layout(
                name="web",
                uuid=world.guest,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:01:02:03",
                kvm=True,
            )
        )
    )
    await world.libvirt.start_domain(world.guest)
    await _report_full_caps(world, running=True)

    # Stub low-level libvirt calls on FakeLibvirt transport
    async def ok_noop(*_a: object, **_kw: object) -> None:
        return None

    async def vol_path(_pool: object, volume: object) -> str:
        return f"/pool/{volume}"

    for name, fn in (
        ("set_domain_vcpus", ok_noop),
        ("set_domain_memory", ok_noop),
        ("attach_domain_device", ok_noop),
        ("detach_domain_device", ok_noop),
        ("resize_domain_block", ok_noop),
        ("get_pool_volume_path", vol_path),
    ):
        setattr(world.libvirt, name, fn)

    # 1) Slice 26: SPICE & Serial console grants
    spice_grant = await world.local.post(f"{BASE}/vms/{vm_id}/console?protocol=spice", {})
    assert spice_grant.status_code == 200 and spice_grant.json()["protocol"] == "spice"
    serial_grant = await world.local.post(f"{BASE}/vms/{vm_id}/console?protocol=serial", {})
    assert serial_grant.status_code == 200 and serial_grant.json()["protocol"] == "serial"

    # 2) Slice 19: Hot-plug CPU/memory on running VM
    vm_now = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    hp_resp = await world.local.post(
        f"{BASE}/vms/{vm_id}/hot-plug/cpu-memory",
        {"vcpus": 4, "memory_mib": 1024, "expected_generation": vm_now["generation"]},
        key(),
    )
    assert hp_resp.status_code == 202
    await world.engine.run_once()
    vm_after_hp = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    assert vm_after_hp["vcpus"] == 4 and vm_after_hp["memory_bytes"] == 1024 * (1 << 20)

    # 3) Slice 19: Hot-plug disk attach & NIC attach
    att_disk = await world.local.post(
        f"{BASE}/vms/{vm_id}/hot-plug/disks/attach",
        {"size_gib": 3, "expected_generation": vm_after_hp["generation"]},
        key(),
    )
    assert att_disk.status_code == 202
    await world.engine.run_once()

    vm_gen = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()["generation"]
    att_nic = await world.local.post(
        f"{BASE}/vms/{vm_id}/hot-plug/nics/attach",
        {"model": "virtio", "vlan_id": 100, "expected_generation": vm_gen},
        key(),
    )
    assert att_nic.status_code == 202
    await world.engine.run_once()

    # 4) Slice 19: Online disk grow
    async with world.local.services.database.transaction() as session:
        root_id = await session.scalar(
            select(VirtualDisk.id).where(
                VirtualDisk.vm_id == vm_id,
                VirtualDisk.role == "root",
            )
        )
    vm_gen = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()["generation"]
    grow_resp = await world.local.post(
        f"{BASE}/vms/{vm_id}/disks/resize",
        {"disk_id": str(root_id), "new_capacity_gib": 4, "expected_generation": vm_gen},
        key(),
    )
    assert grow_resp.status_code == 202
    await world.engine.run_once()

    # 5) Slice 19: Linked VM clone
    vm_gen = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()["generation"]
    clone_resp = await world.local.post(
        f"{BASE}/vms/{vm_id}/clone",
        {"name": "web-linked", "linked": True, "expected_generation": vm_gen},
        key(),
    )
    assert clone_resp.status_code == 202
    await world.engine.run_once()
    clone_task_id = UUID(clone_resp.json()["task_id"])
    clone_task = (await world.local.browser.get(f"{BASE}/tasks/{clone_task_id}")).json()
    assert clone_task["status"] == "SUCCEEDED", clone_task.get("last_error")
    vms_all = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    assert any(item["name"] == "web-linked" and item["adopted"] is True for item in vms_all)

    # 6) Slice 19: Live snapshot with memory on running VM
    async def mock_snap_create(_d: object, snap: object, **_kw: object) -> object:
        return snap

    for snap_attr, snap_fn in (("create_domain_snapshot", mock_snap_create),):
        setattr(world.libvirt, snap_attr, snap_fn)
    vm_gen = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()["generation"]
    snap_resp = await world.local.post(
        f"{BASE}/vms/{vm_id}/snapshots",
        {"name": "live-mem-1", "live": True, "include_memory": True, "expected_generation": vm_gen},
        key(),
    )
    assert snap_resp.status_code == 202
    await world.engine.run_once()
    snaps = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/snapshots")).json()
    assert snaps[0]["live"] is True and snaps[0]["include_memory"] is True and snaps[0]["state"] == "READY"

    # 7) Slice 25: Host lifecycle evacuation & patch orchestration
    stub_agents = _StubHostAgents(world.agents.executor)
    world.local.app.state.agents = stub_agents
    node_detail = (await world.local.browser.get(f"/api/v1/nodes/{world.node_id}")).json()

    # Patch apply rejected before maintenance mode
    refused_patch = await world.local.browser.post(
        f"/api/v1/nodes/{world.node_id}/patches/apply",
        json={"stage": "stage", "notes": "early"},
        headers=headers,
    )
    assert refused_patch.status_code == 422

    evac = await world.local.browser.post(
        f"/api/v1/nodes/{world.node_id}/evacuate",
        json={
            "reason": "kernel upgrade",
            "expected_version": node_detail["summary"]["configuration_version"],
            "timeout_seconds": 30,
        },
        headers=headers,
    )
    assert evac.status_code == 200 and evac.json()["maintenance"] is True and evac.json()["maintenance_ready"] is True

    patch_chk = await world.local.browser.post(f"/api/v1/nodes/{world.node_id}/patches/check", headers=headers)
    assert patch_chk.status_code == 200 and patch_chk.json()["kernel_release"] == "6.12.0-kvm"

    patch_apply = await world.local.browser.post(
        f"/api/v1/nodes/{world.node_id}/patches/apply",
        json={"stage": "stage", "notes": "maintenance window"},
        headers=headers,
    )
    assert patch_apply.status_code == 200 and patch_apply.json()["state"] == "SUCCEEDED"

    runs = (await world.local.browser.get(f"/api/v1/nodes/{world.node_id}/patches")).json()
    assert [r["action"] for r in runs] == ["apply", "check"]
