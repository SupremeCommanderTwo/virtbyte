"""
Reconciliation detection during collection and operator-triggered VM repair.
"""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import MIB, PROJECT, World, adopt_body, build_world, key
from harness import LocalBackend
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.events import EventKind
from virtbyte_backend.models import InfrastructureEvent, ManagedVm, Node, OperationTask, StoragePool, VirtualDisk
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.reconciliation import ReconciliationService
from virtbyte_backend.workers.collector import AgentObserver, Collector, CollectorCallbacks, CollectorOptions
from virtbyte_contracts.agent import CAPABILITY_CLEANUP, CAPABILITY_CONFIGURE, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.observation import NodeObservation

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _adopted(world: World) -> Json:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vms = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    vm: Json = vms[0]
    return vm


def _reconcile_service(world: World, session: AsyncSession) -> ReconciliationService:
    """
    Build a ``ReconciliationService`` bound to ``session``.

    :param world: active test world providing policy and clock.
    :param session: current transaction session.
    """
    policy = world.local.app.state.policy
    clock = world.local.app.state.clock
    admission = Admission(session, policy, clock)
    compute = ComputeService(session, admission, policy, clock)
    provisioning = ProvisioningService(session, admission, PlacementPolicy(policy, True), clock)
    management = ManagementService(session, admission, compute, provisioning, clock)
    return ReconciliationService(session, admission, management, policy, clock)


async def test_collector_hook_records_drift_once_and_clears_when_resolved(world: World) -> None:
    vm = await _adopted(world)
    async with world.local.services.database.transaction() as session:
        await session.execute(update(ManagedVm).where(ManagedVm.id == UUID(vm["id"])).values(desired_power="running"))

    class StubObserver:
        def __init__(self, guest: UUID) -> None:
            self._guest = guest

        async def observe(self, endpoint: str, *, pin: bytes) -> NodeObservation:
            from compute_support import HOST

            return NodeObservation.model_validate(
                {
                    "collected_at_unix_ms": int(world.local.services.clock().timestamp() * 1000),
                    "host": HOST,
                    "hypervisor": {
                        "driver": "QEMU",
                        "libvirt_version": 1,
                        "hypervisor_version": 1,
                        "vms": [
                            {
                                "uuid": str(self._guest),
                                "name": "guest",
                                "state": self.state,
                                "vcpus": 2,
                                "memory_bytes": 512 * MIB,
                            }
                        ],
                    },
                }
            )

        state: str = "stopped"

    async def after_poll(node_id: object) -> int:
        async with world.local.services.database.transaction() as session:
            return await _reconcile_service(world, session).reconcile_node(node_id)

    observer: AgentObserver = StubObserver(world.guest)
    collector = Collector(
        world.local.services.database,
        observer,
        CollectorOptions(world.local.app.state.policy, world.local.app.state.clock, interval=1, concurrency=1),
        CollectorCallbacks(after_poll=after_poll),
    )

    await collector.poll_once()
    await collector.poll_once()

    drifted = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    assert drifted["drift_kind"] == "POWER_MISMATCH"
    assert drifted["drift_detected_at_unix_ms"] is not None

    observer.state = "running"  # type: ignore[attr-defined]
    await collector.poll_once()

    clean = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    assert clean["drift_kind"] is None
    assert clean["drift_detected_at_unix_ms"] is None

    async with world.local.services.database.transaction() as session:
        kinds = [row.kind for row in await session.scalars(select(InfrastructureEvent))]
    assert kinds.count(EventKind.VM_DRIFT_DETECTED.value) == 1
    assert kinds.count(EventKind.VM_DRIFT_RESOLVED.value) == 1


async def test_active_task_suppresses_false_drift(world: World) -> None:
    vm = await _adopted(world)
    async with world.local.services.database.transaction() as session:
        await session.execute(update(ManagedVm).where(ManagedVm.id == UUID(vm["id"])).values(desired_power="running"))

    await world.local.post(
        f"{BASE}/vms/{vm['id']}/actions",
        {"operation": "start", "expected_generation": vm["generation"]},
        key(),
    )

    async with world.local.services.database.transaction() as session:
        changed = await _reconcile_service(world, session).reconcile_node(world.node_id)

    fetched = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    assert changed == 0
    assert fetched["drift_kind"] is None


async def test_reconcile_endpoint_queues_power_repair_and_replays_idempotently(world: World) -> None:
    vm = await _adopted(world)
    async with world.local.services.database.transaction() as session:
        await session.execute(
            update(ManagedVm)
            .where(ManagedVm.id == UUID(vm["id"]))
            .values(desired_power="running", drift_kind="POWER_MISMATCH")
        )

    idem = key()
    first = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"]},
        idem,
    )
    replay = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"]},
        idem,
    )

    assert first.status_code == 202
    assert replay.status_code == 202
    assert first.json()["task_id"] == replay.json()["task_id"]
    assert replay.json()["replayed"] is True

    await world.engine.run_once()
    await world.report()
    after = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    assert after["observed_state"] == "running"


async def test_reconcile_endpoint_refuses_stale_generation_or_clean_vm(world: World) -> None:
    vm = await _adopted(world)

    stale = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"] + 5},
        key(),
    )
    clean = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"]},
        key(),
    )

    assert stale.status_code == 409
    assert clean.status_code == 409


async def _enable_provisioned_repair_host(
    world: World,
    vm_id: UUID,
    *,
    deleted_at: datetime | None = None,
    disk_state: str = "READY",
) -> None:
    """
    Grant configure/cleanup node capabilities and attach a root virtual disk for ``vm_id``.

    :param world: active test world.
    :param vm_id: managed VM UUID.
    :param deleted_at: optional tombstone timestamp.
    :param disk_state: persisted state for the root disk row.
    """
    pool_id = uuid4()
    async with world.local.services.database.transaction() as session:
        await session.execute(
            update(Node)
            .where(Node.id == world.node_id)
            .values(capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_CLEANUP])
        )
        pool = StoragePool(
            id=pool_id,
            node_id=world.node_id,
            pool_uuid=UUID("33333333-3333-3333-3333-333333333333"),
            name="default",
            type="dir",
            state="running",
            capacity_bytes=10 << 30,
            allocation_bytes=2 << 30,
            available_bytes=8 << 30,
            first_seen_at=world.local.services.clock(),
        )
        session.add(pool)
        await session.flush()

        session.add(
            VirtualDisk(
                project_id=PROJECT,
                vm_id=vm_id,
                origin_vm_id=vm_id,
                pool_id=pool_id,
                volume_name="root.qcow2",
                role="root",
                slot=0,
                capacity_bytes=1 << 30,
                state=disk_state,
            )
        )

        values: dict[str, object] = {"origin": "provisioned", "vcpus": 4}
        if deleted_at is not None:
            values["deleted_at"] = deleted_at
        await session.execute(update(ManagedVm).where(ManagedVm.id == vm_id).values(**values))


async def test_reconcile_provisioned_missing_or_size_drifted_vm_queues_configure(world: World) -> None:
    vm = await _adopted(world)
    await _enable_provisioned_repair_host(world, UUID(vm["id"]), disk_state="READY")

    resp = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"]},
        key(),
    )

    assert resp.status_code == 202
    async with world.local.services.database.transaction() as session:
        task = await session.get(OperationTask, UUID(resp.json()["task_id"]))
    assert task is not None
    assert task.kind == "configure"
    assert task.command["configure"]["vcpus"] == 4


async def test_reconcile_deleted_provisioned_unexpected_domain_queues_cleanup(world: World) -> None:
    vm = await _adopted(world)
    now = world.local.services.clock() - timedelta(minutes=1)
    await _enable_provisioned_repair_host(world, UUID(vm["id"]), deleted_at=now, disk_state="RETAINED")

    resp = await world.local.post(
        f"{BASE}/vms/{vm['id']}/reconcile",
        {"expected_generation": vm["generation"]},
        key(),
    )

    assert resp.status_code == 202
    async with world.local.services.database.transaction() as session:
        task = await session.get(OperationTask, UUID(resp.json()["task_id"]))
    assert task is not None
    assert task.kind == "cleanup"
