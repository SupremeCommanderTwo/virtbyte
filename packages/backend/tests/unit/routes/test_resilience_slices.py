"""
Backend route and TaskEngine module tests for Slices 29 (Live Migration), 30 (HA & DRS) and 31 (Fault Tolerance).
"""

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, LoopbackAgents, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume
from sqlalchemy import select

from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_backend.domain.host_evacuation import plan_host_evacuation
from virtbyte_backend.domain.resilience import AffinitySpec, ClusterSnapshot, NodeSnapshot, VmPlacement
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, FaultTolerancePair, ManagedVm, MigrationOperation, Node
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_FAULT_TOLERANCE,
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_LIVE_MIGRATION,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_PROVISIONING,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import HardwareProfile
from virtbyte_contracts.host_lifecycle import HostEvacuateRequest, HostEvacuateResult
from virtbyte_contracts.observation import NodeObservation
from virtbyte_contracts.resilience import (
    HostFenceRequest,
    HostFenceResult,
    MigrationPrepareResult,
    MigrationPrepareSpec,
)

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
POOL_UUID = UUID("77777777-7777-7777-7777-777777777777")
NET_UUID = UUID("88888888-8888-8888-8888-888888888888")


class _ResilienceStubAgents(LoopbackAgents):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.prepare_calls: list[MigrationPrepareSpec] = []
        self.fence_calls: list[HostFenceRequest] = []
        self.evacuate_calls: list[HostEvacuateRequest] = []

    async def prepare_migration(
        self, endpoint: str, *, pin: bytes, spec: MigrationPrepareSpec
    ) -> MigrationPrepareResult:
        self.prepare_calls.append(spec)
        return MigrationPrepareResult(
            ready=True,
            target_uri="qemu+tls://node-2/system",
            cpu_compatible=True,
            shared_pools_verified=list(spec.required_pool_uuids),
            message="ready",
        )

    async def fence_host(self, endpoint: str, *, pin: bytes, request: HostFenceRequest) -> HostFenceResult:
        self.fence_calls.append(request)
        return HostFenceResult(
            fenced=not request.dry_run,
            mode=request.mode,
            stopped_vms=[],
            message="fenced cleanly",
        )

    async def evacuate_host(self, endpoint: str, *, pin: bytes, spec: HostEvacuateRequest) -> HostEvacuateResult:
        self.evacuate_calls.append(spec)
        return HostEvacuateResult(drained_vms=[], remaining_running=[], maintenance_ready=True)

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


def _obs(guest_uuid: UUID | None = None, *, include_pool: bool = True) -> NodeObservation:
    vms = (
        [{"uuid": str(guest_uuid), "name": "mig-vm", "state": "running", "vcpus": 2, "memory_bytes": 512 * (1 << 20)}]
        if guest_uuid is not None
        else []
    )
    pools = (
        [
            {
                "uuid": str(POOL_UUID),
                "name": "shared-pool",
                "type": "dir",
                "state": "running",
                "capacity_bytes": 200 * (1 << 30),
                "allocation_bytes": 0,
                "available_bytes": 200 * (1 << 30),
                "target_path": "/pool",
            }
        ]
        if include_pool
        else []
    )
    return NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(time.time() * 1000),
            "capabilities": [
                CAPABILITY_VM_ACTIONS,
                CAPABILITY_CONFIGURE,
                CAPABILITY_PROVISIONING,
                CAPABILITY_ONLINE_OPS,
                CAPABILITY_HOST_LIFECYCLE,
                CAPABILITY_LIVE_MIGRATION,
                CAPABILITY_FAULT_TOLERANCE,
            ],
            "host": {
                **HOST,
                "logical_cpus": 16,
                "memory_total_bytes": 32 * (1 << 30),
                "memory_available_bytes": 28 * (1 << 30),
            },
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 10010000,
                "hypervisor_version": 9001000,
                "vms": vms,
                "storage_pools": pools,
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


async def _add_peer_node(world: World, name: str = "node-2") -> UUID:
    async with world.local.services.database.transaction() as session:
        peer = Node(
            id=uuid4(),
            cluster_id=DEFAULT_CLUSTER_ID,
            name=name,
            endpoint=f"https://{name}:8443",
            certificate_sha256=uuid4().bytes + uuid4().bytes,
        )
        session.add(peer)
        await session.flush()
        peer_id = peer.id

    await world.local.services.nodes.record_observation(peer_id, _obs())
    return peer_id


async def test_live_migration_ha_drs_and_fault_tolerance_end_to_end(world: World, tmp_path: Path) -> None:
    await world.libvirt.define_pool(
        f"<pool type='dir'><name>shared-pool</name><uuid>{POOL_UUID}</uuid><target><path>/pool</path></target></pool>"
    )
    net = await world.libvirt.define_network(
        f"<network><name>default</name><uuid>{NET_UUID}</uuid><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await world.libvirt.start_pool(POOL_UUID)
    await world.libvirt.start_network(net)

    await world.local.services.nodes.record_observation(world.node_id, _obs(world.guest))
    peer_id = await _add_peer_node(world, "node-2")
    peer3_id = await _add_peer_node(world, "node-3")

    res_agents = _ResilienceStubAgents(world.agents.executor)
    world.local.app.state.agents = res_agents
    world.engine._agents = res_agents
    headers = await _csrf(world.local)

    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    assert await world.engine.run_once()
    vm_resp = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm_resp["id"])

    async with world.local.services.database.transaction() as session:
        row = (await session.execute(select(ManagedVm).where(ManagedVm.id == vm_id))).scalar_one()
        row.origin = "provisioned"
        row.adopted = True

    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    await world.libvirt.create_pool_volume(
        POOL_UUID, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 30))
    )
    await world.libvirt.undefine_domain(world.guest)
    dom = await world.libvirt.define_domain(
        build_domain(
            Layout(
                name="mig-vm",
                uuid=world.guest,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:aa:bb:33",
                kvm=True,
            )
        )
    )
    await world.libvirt.start_domain(dom)

    lifecycle = Lifecycle(
        world.libvirt,
        LifecyclePolicy(
            frozenset({POOL_UUID}),
            LifecyclePermissions(
                allow_delete=True,
                allow_cleanup=True,
                allow_online_ops=True,
                allow_live_migration=True,
                allow_fault_tolerance=True,
            ),
            networks=frozenset({NET_UUID}),
        ),
        journal=world.journal,
    )
    world.agents.executor = CommandExecutor(
        world.libvirt,
        world.journal,
        CommandPolicy(world.node_id, shutdown_wait=0.05, poll=0.01),
        GuestHandlers(lifecycle=lifecycle),
    )
    res_agents.executor = world.agents.executor

    gen = int(vm_resp["generation"])
    # Slice 31: Enable FT first, verify migration is blocked while FT protected, failover FT, then disable FT.
    ft_enable = await world.local.browser.post(
        f"{BASE}/vms/{vm_id}/fault-tolerance",
        headers={**headers, "Idempotency-Key": str(key())},
        json={"secondary_node_id": str(peer_id), "expected_generation": gen, "experimental_colo": True},
    )
    assert ft_enable.status_code == 202, ft_enable.text
    assert await world.engine.run_once()
    gen += 1

    blocked_mig = await world.local.browser.post(
        f"{BASE}/vms/{vm_id}/migrate/live",
        headers={**headers, "Idempotency-Key": str(key())},
        json={"target_node_id": str(peer_id), "expected_generation": gen, "require_shared_storage": False},
    )
    assert blocked_mig.status_code == 409

    # Failover secondary using an isolated peer journal just like a real second host agent
    peer_journal = CommandJournal(tmp_path / "peer2-ops")
    try:
        res_agents.executor = CommandExecutor(
            world.libvirt,
            peer_journal,
            CommandPolicy(peer_id, shutdown_wait=0.05, poll=0.01),
            GuestHandlers(lifecycle=lifecycle),
        )
        ft_failover = await world.local.browser.post(
            f"{BASE}/vms/{vm_id}/fault-tolerance/failover",
            headers={**headers, "Idempotency-Key": str(key())},
            json={"expected_generation": gen},
        )
        assert ft_failover.status_code == 202, ft_failover.text
        assert await world.engine.run_once()
        gen += 1

        ft_view = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/fault-tolerance")).json()
        assert ft_view["state"] == "failed_over"
        assert ft_view["primary_node_id"] == str(peer_id)

        # Disable FT before live migration
        ft_disable = await world.local.browser.delete(
            f"{BASE}/vms/{vm_id}/fault-tolerance",
            headers={**headers, "Idempotency-Key": str(key())},
        )
        assert ft_disable.status_code == 202
        assert await world.engine.run_once()
        gen += 1
        assert (await world.local.browser.get(f"{BASE}/vms/{vm_id}/fault-tolerance")).json()["state"] == "disabled"
        await world.local.services.nodes.record_observation(peer_id, _obs(world.guest))

        mig_resp = await world.local.browser.post(
            f"{BASE}/vms/{vm_id}/migrate/live",
            headers={**headers, "Idempotency-Key": str(key())},
            json={
                "target_node_id": str(peer3_id),
                "expected_generation": gen,
                "bandwidth_mbps": 1000,
                "max_downtime_ms": 200,
                "post_copy": True,
                "require_shared_storage": True,
            },
        )
        assert mig_resp.status_code == 202, mig_resp.text
        assert len(res_agents.prepare_calls) == 1
        assert await world.engine.run_once()
    finally:
        peer_journal.close()

    migs = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/migrations")).json()
    assert migs[0]["state"] == "completed"
    assert migs[0]["target_node_id"] == str(peer3_id)

    # Slice 30: Cluster HA policy, resource pool, affinity rule, DRS evaluate/apply & HA failover
    cluster_base = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience"
    pol = await world.local.browser.put(
        f"{cluster_base}/policy",
        headers=headers,
        json={
            "ha_enabled": True,
            "admission_control_percent": 20,
            "fencing_mode": "shutdown",
            "drs_enabled": True,
            "drs_mode": "manual",
            "target_imbalance_percent": 1,
        },
    )
    assert pol.status_code == 200
    assert pol.json()["ha_enabled"] is True

    pool_created = await world.local.browser.post(
        f"{cluster_base}/resource-pools",
        headers=headers,
        json={"name": "prod-pool", "cpu_shares": 4000, "memory_shares": 4000},
    )
    assert pool_created.status_code == 201
    pool_id = pool_created.json()["id"]

    rule_created = await world.local.browser.post(
        f"{cluster_base}/affinity-rules",
        headers=headers,
        json={
            "name": "pin-to-healthy",
            "rule_type": "vm_to_host_should",
            "vm_ids": [str(vm_id)],
            "node_ids": [str(peer_id)],
        },
    )
    assert rule_created.status_code == 201
    rule_id = rule_created.json()["id"]

    drs_eval = await world.local.browser.post(f"{cluster_base}/drs/evaluate", headers=headers)
    assert drs_eval.status_code == 200

    # Inject skewed VM load on peer3_id so DRS generates an actionable recommendation cleanly
    async with world.local.services.database.transaction() as session:
        session.add(
            ManagedVm(
                id=uuid4(),
                project_id=PROJECT,
                node_id=peer3_id,
                libvirt_uuid=uuid4(),
                name="skew-a",
                vcpus=6,
                memory_bytes=8 * (1 << 30),
                desired_power="running",
                origin="provisioned",
                adopted=True,
            )
        )
        session.add(
            ManagedVm(
                id=uuid4(),
                project_id=PROJECT,
                node_id=peer3_id,
                libvirt_uuid=uuid4(),
                name="skew-b",
                vcpus=6,
                memory_bytes=8 * (1 << 30),
                desired_power="running",
                origin="provisioned",
                adopted=True,
            )
        )
    drs_eval2 = await world.local.browser.post(f"{cluster_base}/drs/evaluate", headers=headers)
    assert drs_eval2.status_code == 200
    assert len(drs_eval2.json()["recommendations"]) >= 1
    first_rec_id = drs_eval2.json()["recommendations"][0]["id"]

    dismiss = await world.local.browser.post(
        f"{cluster_base}/drs/recommendations/{first_rec_id}/dismiss", headers=headers
    )
    assert dismiss.status_code == 200
    assert dismiss.json()["status"] == "dismissed"

    # Trigger HA failover for peer3_id
    failover = await world.local.browser.post(
        f"{cluster_base}/ha/failover",
        headers=headers,
        json={"failed_node_id": str(peer3_id), "reason": "node power loss", "dry_run": False},
    )
    assert failover.status_code == 200, failover.text
    ha_body = failover.json()
    assert ha_body["fencing_state"] == "fenced"
    assert len(ha_body["restarted_vm_ids"]) >= 1
    assert len(res_agents.fence_calls) == 1

    # Verify DB persistence cleanly
    async with world.local.services.database.transaction() as session:
        mig_count = len(list((await session.execute(select(MigrationOperation))).scalars()))
        ft_count = len(list((await session.execute(select(FaultTolerancePair))).scalars()))
        assert mig_count == 1
        assert ft_count == 1

    assert (
        await world.local.browser.delete(f"{cluster_base}/affinity-rules/{rule_id}", headers=headers)
    ).status_code == 204
    assert (
        await world.local.browser.delete(f"{cluster_base}/resource-pools/{pool_id}", headers=headers)
    ).status_code == 204


def test_resolve_target_uri_derives_remote_uri_for_hostless_local_libvirt_uri() -> None:
    from virtbyte_backend.services.resilience.migration import _resolve_target_uri

    assert _resolve_target_uri("qemu:///system", "https://hv2.internal:8443", encrypted=True) == (
        "qemu+tls://hv2.internal/system"
    )
    assert _resolve_target_uri("qemu:///system", "https://hv2.internal:8443", encrypted=False) == (
        "qemu+tcp://hv2.internal/system"
    )
    assert _resolve_target_uri("qemu+tls://custom-hv2/system", "https://hv2.internal:8443", encrypted=True) == (
        "qemu+tls://custom-hv2/system"
    )


def test_plan_host_evacuation_respects_capacity_affinity_and_exclusions() -> None:
    source, peer_a, peer_b, maint = uuid4(), uuid4(), uuid4(), uuid4()
    vm1, vm2, vm3, vm_excluded = uuid4(), uuid4(), uuid4(), uuid4()
    gib = 1 << 30
    nodes = [
        NodeSnapshot(source, "src", True, True, 16, 32 * gib, 10, 12 * gib),
        NodeSnapshot(peer_a, "peer-a", True, False, 4, 8 * gib, 0, 0),
        NodeSnapshot(peer_b, "peer-b", True, False, 16, 32 * gib, 0, 0),
        NodeSnapshot(maint, "maint", True, True, 16, 32 * gib, 0, 0),
    ]
    vms = [
        VmPlacement(vm1, source, 4, 4 * gib, running=True),
        VmPlacement(vm2, source, 4, 4 * gib, running=True),
        VmPlacement(vm3, source, 24, 64 * gib, running=True),
        VmPlacement(vm_excluded, source, 1, 1 * gib, running=True),
    ]
    rules = [AffinitySpec(rule_type="vm_anti_affinity", vm_ids=frozenset({vm1, vm2}), node_ids=frozenset())]

    plan = plan_host_evacuation(source, ClusterSnapshot(nodes, vms, rules), excluded_vms=frozenset({vm_excluded}))
    targets = {move.vm_id: move.target_node_id for move in plan.moves}
    assert set(targets) == {vm1, vm2}
    assert targets[vm1] != targets[vm2]
    assert set(targets.values()) == {peer_a, peer_b}
    assert plan.unplaced == (vm3,)


async def test_host_evacuate_live_migrates_and_drs_apply_all_executes_batch(world: World) -> None:
    await world.local.services.nodes.record_observation(world.node_id, _obs(world.guest))
    peer2_id = await _add_peer_node(world, "node-2")
    peer3_id = await _add_peer_node(world, "node-3")
    res_agents = _ResilienceStubAgents(world.agents.executor)
    world.local.app.state.agents = res_agents
    headers = await _csrf(world.local)

    # Create one adopted running VM on world.node_id and one non-migratable VM requiring shutdown
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    assert await world.engine.run_once()
    vm_row = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm_row["id"])
    extra_guest = uuid4()
    skew2_guest = uuid4()
    obs_peer2 = _obs(extra_guest)
    assert obs_peer2.hypervisor is not None
    obs_peer2.hypervisor.vms.append(
        obs_peer2.hypervisor.vms[0].model_copy(update={"uuid": skew2_guest, "name": "skew-2"})
    )
    await world.local.services.nodes.record_observation(peer2_id, obs_peer2)

    async with world.local.services.database.transaction() as session:
        managed = (await session.execute(select(ManagedVm).where(ManagedVm.id == vm_id))).scalar_one()
        managed.origin = "provisioned"
        managed.adopted = True
        managed.desired_power = "running"

        session.add_all(
            [
                ManagedVm(
                    id=uuid4(),
                    project_id=PROJECT,
                    node_id=peer2_id,
                    libvirt_uuid=extra_guest,
                    name="skew-1",
                    vcpus=4,
                    memory_bytes=4 * (1 << 30),
                    desired_power="running",
                    origin="provisioned",
                    adopted=True,
                ),
                ManagedVm(
                    id=uuid4(),
                    project_id=PROJECT,
                    node_id=peer2_id,
                    libvirt_uuid=skew2_guest,
                    name="skew-2",
                    vcpus=4,
                    memory_bytes=4 * (1 << 30),
                    desired_power="running",
                    origin="provisioned",
                    adopted=True,
                ),
            ]
        )

    # Dry-run host evacuation previews target node move
    node_view = (await world.local.browser.get(f"/api/v1/nodes/{world.node_id}")).json()
    dry = await world.local.browser.post(
        f"/api/v1/nodes/{world.node_id}/evacuate",
        headers=headers,
        json={
            "reason": "kernel upgrade",
            "expected_version": node_view["summary"]["configuration_version"],
            "dry_run": True,
        },
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["maintenance"] is False
    assert len(dry_body["planned_moves"]) == 1
    assert dry_body["planned_moves"][0]["status"] == "planned"

    # Real auto evacuation queues live migration for vm_id and excludes its libvirt UUID from agent shutdown
    evac = await world.local.browser.post(
        f"/api/v1/nodes/{world.node_id}/evacuate",
        headers=headers,
        json={
            "reason": "kernel upgrade",
            "expected_version": node_view["summary"]["configuration_version"],
            "dry_run": False,
            "strategy": "auto",
        },
    )
    assert evac.status_code == 200, evac.text
    evac_body = evac.json()
    assert evac_body["maintenance"] is True
    assert evac_body["migrated_vms"] == [str(vm_id)]
    assert len(evac_body["migration_task_ids"]) == 1
    assert evac_body["planned_moves"][0]["status"] == "queued"
    assert world.guest in res_agents.evacuate_calls[-1].exclude_vm_uuids

    # DRS evaluate -> evaluate again clears duplicates -> apply-all queues remaining proposed recommendations
    cluster_base = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience"
    assert (await world.local.browser.post(f"{cluster_base}/drs/evaluate", headers=headers)).status_code == 200
    eval2 = await world.local.browser.post(f"{cluster_base}/drs/evaluate", headers=headers)
    assert eval2.status_code == 200
    recs = (await world.local.browser.get(f"{cluster_base}/drs/recommendations")).json()
    proposed = [r for r in recs if r["status"] == "proposed"]
    assert len(proposed) >= 1 and len(proposed) == len(eval2.json()["recommendations"])
    assert peer3_id is not None

    applied_all = await world.local.browser.post(
        f"{cluster_base}/drs/apply-all",
        headers={**headers, "Idempotency-Key": str(key())},
    )
    assert applied_all.status_code == 200, applied_all.text
    assert all(item["status"] != "proposed" for item in applied_all.json())
