"""
Backend backups HTTP API, TaskEngine settlement, restore, schedules, and retention pruning.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import LocalBackend
from sqlalchemy import update

from virtbyte_agent.integrations.backup_store import BackupStore
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy, LifecycleStores
from virtbyte_backend.models import ManagedVm, Node, Project, StoragePool, VirtualDisk, VmBackup
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.backups import BackupService
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions
from virtbyte_contracts.agent import CAPABILITY_BACKUP, CAPABILITY_VM_ACTIONS

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
POOL_UUID = UUID("44444444-4444-4444-4444-444444444444")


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
    def __init__(self, volumes: dict[str, bytes], name: str) -> None:
        self._buf = bytearray()
        self._volumes = volumes
        self._name = name

    async def write(self, chunk: bytes) -> None:
        self._buf.extend(chunk)

    async def close(self) -> None:
        self._volumes[self._name] = bytes(self._buf)


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _prepare_backup_vm(world: World, tmp_path: Path) -> tuple[Json, dict[str, bytes], BackupStore]:
    """
    Create a stopped provisioned VM wired with a ``BackupStore``-enabled loopback agent.

    :param world: active test world.
    :param tmp_path: temp directory for host backup store.
    """
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm: Json = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    vm_id = UUID(vm["id"])
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    volumes: dict[str, bytes] = {root_vol: b"initial-disk-image-bytes" * 16}

    async def fake_download(_pool: object, volume: object, *_args: object, **_kwargs: object) -> _MemReadStream:
        return _MemReadStream(volumes[str(volume)])

    async def fake_upload(_pool: object, volume: object, *_args: object, **_kwargs: object) -> _MemWriteStream:
        return _MemWriteStream(volumes, str(volume))

    world.libvirt.download_pool_volume = fake_download  # type: ignore[assignment]
    world.libvirt.upload_pool_volume = fake_upload  # type: ignore[assignment]

    store = BackupStore(tmp_path / "backups")
    lifecycle = Lifecycle(
        world.libvirt,
        LifecyclePolicy(frozenset({POOL_UUID}), LifecyclePermissions(allow_delete=False, allow_cleanup=False)),
        stores=LifecycleStores(backup_store=store),
    )
    executor = CommandExecutor(
        world.libvirt,
        world.journal,
        CommandPolicy(world.node_id, shutdown_wait=0.05),
        GuestHandlers(lifecycle=lifecycle),
    )
    world.agents.executor = executor
    world.engine = TaskEngine(
        world.local.services.database,
        world.agents,
        TaskEngineOptions(world.local.clock, interval=1, concurrency=4, jitter=lambda: 1.0),
    )

    pool_id = uuid4()
    async with world.local.services.database.transaction() as session:
        await session.execute(
            update(Node).where(Node.id == world.node_id).values(capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_BACKUP])
        )
        session.add(
            StoragePool(
                id=pool_id,
                node_id=world.node_id,
                pool_uuid=POOL_UUID,
                name="default",
                type="dir",
                state="running",
                capacity_bytes=20 << 30,
                allocation_bytes=2 << 30,
                available_bytes=18 << 30,
                first_seen_at=world.local.services.clock(),
            )
        )
        await session.flush()
        session.add(
            VirtualDisk(
                project_id=PROJECT,
                vm_id=vm_id,
                origin_vm_id=vm_id,
                pool_id=pool_id,
                volume_name=root_vol,
                role="root",
                slot=0,
                capacity_bytes=1 << 30,
                state="READY",
            )
        )
        await session.execute(update(ManagedVm).where(ManagedVm.id == vm_id).values(origin="provisioned"))
    return vm, volumes, store


async def test_backup_create_restore_and_delete_round_trip(world: World, tmp_path: Path) -> None:
    vm, volumes, store = await _prepare_backup_vm(world, tmp_path)
    vm_id = vm["id"]
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    original_bytes = volumes[root_vol]

    idem = key()
    created = await world.local.post(
        f"{BASE}/vms/{vm_id}/backups",
        {"name": "nightly-snap", "expected_generation": vm["generation"]},
        idem,
    )
    replay = await world.local.post(
        f"{BASE}/vms/{vm_id}/backups",
        {"name": "nightly-snap", "expected_generation": vm["generation"]},
        idem,
    )
    assert created.status_code == 202 and replay.status_code == 202
    assert replay.json()["replayed"] is True

    await world.engine.run_once()

    listed = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/backups")).json()
    assert len(listed) == 1
    backup = listed[0]
    assert backup["state"] == "READY"
    assert backup["size_bytes"] == len(original_bytes)
    assert root_vol in backup["checksums"]

    volumes[root_vol] = b"overwritten-bytes"
    vm_now = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()

    wrong_confirm = await world.local.post(
        f"{BASE}/vms/{vm_id}/backups/{backup['id']}/restore",
        {"confirmation_name": "wrong", "expected_generation": vm_now["generation"]},
        key(),
    )
    assert wrong_confirm.status_code == 422

    restored = await world.local.post(
        f"{BASE}/vms/{vm_id}/backups/{backup['id']}/restore",
        {"confirmation_name": "nightly-snap", "expected_generation": vm_now["generation"]},
        key(),
    )
    assert restored.status_code == 202
    await world.engine.run_once()
    assert volumes[root_vol] == original_bytes

    vm_after = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()
    deleted = await world.local.post(
        f"{BASE}/vms/{vm_id}/backups/{backup['id']}/delete",
        {"expected_generation": vm_after["generation"]},
        key(),
    )
    assert deleted.status_code == 202
    await world.engine.run_once()

    assert (await world.local.browser.get(f"{BASE}/vms/{vm_id}/backups")).json() == []
    assert not store.directory_for(UUID(backup["id"])).exists()


async def test_backup_schedule_trigger_and_retention_pruning(world: World, tmp_path: Path) -> None:
    vm, _, _ = await _prepare_backup_vm(world, tmp_path)
    vm_id = vm["id"]

    bad_cron = await world.local.post(
        f"{BASE}/vms/{vm_id}/backup-schedules",
        {"name": "bad", "cron_expr": "99 99 * * *", "retention_count": 2},
    )
    assert bad_cron.status_code == 422

    sched_resp = await world.local.post(
        f"{BASE}/vms/{vm_id}/backup-schedules",
        {"name": "daily", "cron_expr": "0 * * * *", "retention_count": 2},
    )
    assert sched_resp.status_code == 201
    sched_id = UUID(sched_resp.json()["id"])

    # Seed 2 older READY backups tied to schedule
    now = world.local.services.clock()
    async with world.local.services.database.transaction() as session:
        for idx in range(2):
            session.add(
                VmBackup(
                    project_id=PROJECT,
                    vm_id=UUID(vm_id),
                    node_id=world.node_id,
                    schedule_id=sched_id,
                    name=f"old-{idx}",
                    state="READY",
                    created_at=now - timedelta(hours=3 - idx),
                )
            )

    world.local.clock.advance(timedelta(hours=2))
    queued = await _run_schedule_tick(world)

    assert queued == 1
    await world.engine.run_once()

    backups = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/backups")).json()
    assert len(backups) == 2
    assert any(b["name"].startswith("daily-") and b["state"] == "READY" for b in backups)


async def test_backup_schedules_skip_quota_and_busy_vm_without_partial_records(world: World, tmp_path: Path) -> None:
    vm, _, _ = await _prepare_backup_vm(world, tmp_path)
    vm_id = vm["id"]
    schedule_url = f"{BASE}/vms/{vm_id}/backup-schedules"
    backup_url = f"{BASE}/vms/{vm_id}/backups"
    name = "a" * 128
    for label in (name, "other"):
        response = await world.local.post(schedule_url, {"name": label, "cron_expr": "0 * * * *"})
        assert response.status_code == 201

    async with world.local.services.database.transaction() as session:
        await session.execute(update(Project).where(Project.id == PROJECT).values(max_backup_bytes=0))

    world.local.clock.advance(timedelta(hours=2))
    assert await _run_schedule_tick(world) == 0
    assert (await world.local.browser.get(backup_url)).json() == []

    async with world.local.services.database.transaction() as session:
        await session.execute(update(Project).where(Project.id == PROJECT).values(max_backup_bytes=200 << 30))

    world.local.clock.advance(timedelta(hours=2))
    assert await _run_schedule_tick(world) == 1
    backups = (await world.local.browser.get(backup_url)).json()
    assert len(backups) == 1
    assert len(backups[0]["name"]) == 128
    assert backups[0]["name"].endswith(world.local.clock().strftime("-%Y%m%d-%H%M%S"))
    assert backups[0]["state"] == "QUEUED"

    schedules = (await world.local.browser.get(schedule_url)).json()
    assert all(schedule["last_run_at_unix_ms"] is not None for schedule in schedules)
    assert all(schedule["next_run_at_unix_ms"] > int(world.local.clock().timestamp() * 1000) for schedule in schedules)


async def _run_schedule_tick(world: World) -> int:
    """
    Refresh the host and execute the backup schedule tick in a transaction.

    :param world: backup test world.
    """
    await world.report()
    async with world.local.services.database.transaction() as session:
        await session.execute(
            update(Node).where(Node.id == world.node_id).values(capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_BACKUP])
        )
        policy = world.local.app.state.policy
        clock = world.local.app.state.clock
        admission = Admission(session, policy, clock)
        mgmt = ManagementService(
            session,
            admission,
            ComputeService(session, admission, policy, clock),
            ProvisioningService(session, admission, PlacementPolicy(policy, True), clock),
            clock,
        )
        return await BackupService(session, admission, mgmt, clock).run_due_schedules()
