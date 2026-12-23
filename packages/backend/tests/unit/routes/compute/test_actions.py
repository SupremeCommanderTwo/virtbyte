"""
Start and shutdown: intent, generations, maintenance and the engine's delivery.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import LocalBackend
from sqlalchemy import select

from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import OperationTask
from virtbyte_contracts.commands import CommandKind, CommandOutcome, CommandRequest, CommandResponse

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def adopted(world: World) -> Json:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vms = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    vm: Json = vms[0]
    return vm


async def act(world: World, vm: Json, operation: str, *, generation: int | None = None) -> Any:
    return await world.local.post(
        f"{BASE}/vms/{vm['id']}/actions",
        {"operation": operation, "expected_generation": generation or vm["generation"]},
        key(),
    )


async def task(world: World, accepted: Json) -> Json:
    body: Json = (await world.local.browser.get(accepted["task_url"])).json()
    return body


async def only_task(world: World) -> OperationTask:
    async with world.local.services.database.transaction() as session:
        task: OperationTask | None = (
            await session.scalars(select(OperationTask).order_by(OperationTask.id.desc()))
        ).first()
    assert task is not None
    return task


async def test_start_then_shutdown_walk_the_guest_through_its_power_states(world: World) -> None:
    vm = await adopted(world)

    started = await act(world, vm, "start")
    await world.engine.run_once()
    running = await task(world, started.json())
    vm = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    stopped_response = await act(world, vm, "shutdown")
    await world.engine.run_once()
    stopped = await task(world, stopped_response.json())

    assert started.status_code == 202
    assert (running["status"], running["observed_state"]) == ("SUCCEEDED", "running")
    assert (vm["generation"], vm["desired_power"]) == (2, "running")
    assert (stopped["status"], stopped["observed_state"]) == ("SUCCEEDED", "stopped")
    assert await world.libvirt.get_domain_state(world.guest) == 5


async def test_the_response_records_intent_only(world: World) -> None:
    vm = await adopted(world)

    started = await act(world, vm, "start")

    assert (await task(world, started.json()))["status"] == "PENDING"
    assert await world.libvirt.get_domain_state(world.guest) == 5


async def test_a_stale_generation_a_busy_vm_and_an_unadopted_vm_are_refused(world: World) -> None:
    unadopted = await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    vm_id = unadopted.json()["vm_id"]
    early = await world.local.post(
        f"{BASE}/vms/{vm_id}/actions", {"operation": "start", "expected_generation": 1}, key()
    )
    await world.engine.run_once()
    vm = (await world.local.browser.get(f"{BASE}/vms/{vm_id}")).json()

    stale = await act(world, vm, "start", generation=vm["generation"] + 1)
    first = await act(world, vm, "start")
    busy = await act(world, vm, "shutdown", generation=vm["generation"] + 1)

    assert early.status_code == 409
    assert stale.status_code == 409
    assert first.status_code == 202
    assert busy.status_code == 409


async def test_idempotent_actions_replay_and_cannot_be_reused_for_other_intent(world: World) -> None:
    vm = await adopted(world)
    headers = key()
    body = {"operation": "start", "expected_generation": vm["generation"]}
    url = f"{BASE}/vms/{vm['id']}/actions"

    first = await world.local.post(url, body, headers)
    again = await world.local.post(url, body, headers)
    other = await world.local.post(url, {**body, "operation": "shutdown"}, headers)

    assert first.json()["task_id"] == again.json()["task_id"]
    assert again.json()["replayed"] is True
    assert other.status_code == 409


async def test_concurrent_actions_on_one_vm_let_exactly_one_win(world: World) -> None:
    vm = await adopted(world)

    responses = await asyncio.gather(*(act(world, vm, "start") for _ in range(6)))

    assert sorted(response.status_code for response in responses) == [202] + [409] * 5


async def test_maintenance_blocks_new_starts(world: World) -> None:
    vm = await adopted(world)
    await world.local.post(
        f"/api/v1/nodes/{world.node_id}/maintenance", {"enabled": True, "reason": "patching", "expected_version": 0}
    )

    refused = await act(world, vm, "start")

    assert refused.status_code == 409
    assert "maintenance" in refused.json()["detail"]


async def test_maintenance_holds_a_start_that_was_queued_before_it(world: World) -> None:
    vm = await adopted(world)
    queued = await act(world, vm, "start")
    await world.local.post(
        f"/api/v1/nodes/{world.node_id}/maintenance", {"enabled": True, "reason": "patching", "expected_version": 0}
    )

    await world.engine.run_once()
    held = await task(world, queued.json())

    assert (held["status"], held["attempts"]) == ("PENDING", 0)


async def test_a_shutdown_is_still_delivered_during_maintenance(world: World) -> None:
    vm = await adopted(world)
    started = await act(world, vm, "start")
    await world.engine.run_once()
    vm = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    await world.local.post(
        f"/api/v1/nodes/{world.node_id}/maintenance", {"enabled": True, "reason": "patching", "expected_version": 0}
    )

    shutdown = await act(world, vm, "shutdown")
    await world.engine.run_once()

    assert (await task(world, started.json()))["status"] == "SUCCEEDED"
    assert (await task(world, shutdown.json()))["status"] == "SUCCEEDED"


async def test_an_unreachable_agent_is_retried_with_backoff_and_the_same_command(world: World) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")
    world.agents.scripted = [AgentError("unreachable")]

    await world.engine.run_once()
    waiting = await task(world, accepted.json())
    await world.engine.run_once()
    too_early = await task(world, accepted.json())
    world.local.clock.advance(timedelta(minutes=1))
    await world.engine.run_once()
    done = await task(world, accepted.json())

    assert (waiting["status"], waiting["attempts"]) == ("WAITING", 1)
    assert "unreachable" in waiting["last_error"]
    assert too_early["attempts"] == 1
    assert (done["status"], done["attempts"]) == ("SUCCEEDED", 2)
    sent = {call.command_id for call in world.agents.calls[-2:]}
    assert len(sent) == 1


async def test_a_guest_that_ignores_shutdown_keeps_the_task_waiting(world: World) -> None:
    vm = await adopted(world)
    await act(world, vm, "start")
    await world.engine.run_once()
    vm = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    original = world.libvirt.shutdown_domain

    async def ignore(*_: object, **__: object) -> None:
        return None

    world.libvirt.shutdown_domain = ignore  # type: ignore[method-assign]
    accepted = await act(world, vm, "shutdown")
    await world.engine.run_once()
    waiting = await task(world, accepted.json())
    world.libvirt.shutdown_domain = original  # type: ignore[method-assign]
    world.local.clock.advance(timedelta(minutes=1))
    await world.engine.run_once()
    done = await task(world, accepted.json())

    assert (waiting["status"], waiting["stage"]) == ("WAITING", "waiting-for-guest")
    assert done["status"] == "SUCCEEDED"


async def answer_with(request: CommandRequest, **changes: Any) -> CommandResponse:
    fields: dict[str, Any] = {
        "command_id": request.command_id,
        "outcome": CommandOutcome.SUCCEEDED,
        "stage": "lie",
    } | changes
    return CommandResponse(**fields)


@pytest.mark.parametrize(
    "lie",
    [
        {"observed_state": "stopped"},
        {"observed_state": None},
        {"command_id": "00000000-0000-0000-0000-000000000042", "observed_state": "running"},
    ],
)
async def test_an_agent_cannot_complete_a_task_with_an_invalid_success(world: World, lie: dict[str, Any]) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")

    async def scripted(request: CommandRequest) -> CommandResponse:
        return await answer_with(request, **lie)

    world.agents.scripted = [scripted]
    await world.engine.run_once()

    current = await task(world, accepted.json())
    assert current["status"] == "WAITING"
    assert current["observed_state"] is None
    assert await world.libvirt.get_domain_state(world.guest) == 5


async def test_a_refusal_fails_the_task_for_good(world: World) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")

    async def refuse(request: CommandRequest) -> CommandResponse:
        return await answer_with(request, outcome=CommandOutcome.FAILED, message="no", stage="refused")

    world.agents.scripted = [refuse]
    await world.engine.run_once()

    failed = await task(world, accepted.json())
    assert (failed["status"], failed["last_error"]) == ("FAILED", "no")
    assert (await act(world, vm, "start", generation=vm["generation"] + 1)).status_code == 202


async def test_an_expired_lease_redelivers_the_same_command(world: World) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")
    started = asyncio.Event()
    release = asyncio.Event()

    async def hang(request: CommandRequest) -> CommandResponse:
        started.set()
        await release.wait()
        return await answer_with(request, observed_state="running")

    world.agents.scripted = [hang]
    first = asyncio.create_task(world.engine.run_once())
    await started.wait()
    world.local.clock.advance(timedelta(minutes=2))
    await world.engine.run_once()
    release.set()
    await first

    current = await task(world, accepted.json())
    commands = {call.command_id for call in world.agents.calls if call.kind == "start"}
    assert current["status"] == "SUCCEEDED"
    assert current["attempts"] == 2
    assert len(commands) == 1
    assert current["stage"] == "started"


async def test_revoked_nodes_receive_nothing(world: World) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")
    await world.local.services.nodes.revoke(world.node_id, audit=AuditContext("test", "t"))

    delivered = await world.engine.run_once()

    assert delivered == 0
    assert (await task(world, accepted.json()))["status"] == "PENDING"


async def test_the_engine_loop_delivers_when_woken_and_stops_on_request(world: World) -> None:
    vm = await adopted(world)
    accepted = await act(world, vm, "start")

    world.engine.start()
    world.engine.wake()
    for _ in range(100):
        if (await task(world, accepted.json()))["status"] == "SUCCEEDED":
            break
        await asyncio.sleep(0.02)
    await world.engine.stop()

    assert (await task(world, accepted.json()))["status"] == "SUCCEEDED"


async def test_stale_uploader_does_not_send_a_command(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions, engine
    from virtbyte_backend.workers.tasks.delivery import LocalFile

    vm = await adopted(world)
    accepted = await act(world, vm, "start")
    started = asyncio.Event()
    release = asyncio.Event()
    first = TaskEngine(
        world.local.services.database, world.agents, TaskEngineOptions(world.local.clock, interval=1, concurrency=1)
    )

    async def pending(*_args: object) -> LocalFile:
        return LocalFile("a" * 64, 1, Path("image"))

    async def blocked(*_args: object) -> None:
        started.set()
        await release.wait()

    with monkeypatch.context() as scoped:
        scoped.setattr(engine, "resolve_image_transfer", pending)
        scoped.setattr(engine, "upload_artifact", blocked)
        worker = asyncio.create_task(first.run_once())
        await asyncio.wait_for(started.wait(), 5)

    try:
        assert await first.run_once() == 0
        world.local.clock.advance(timedelta(minutes=2))
        await world.engine.run_once()
    finally:
        release.set()
        await worker

    assert (await task(world, accepted.json()))["status"] == "SUCCEEDED"
    assert len([r for r in world.agents.calls if r.kind == CommandKind.START]) == 1


async def test_one_slot_only_claims_one_vm_while_blocked(world: World) -> None:
    from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions

    await adopted(world)
    second = await world.define("second")
    await world.local.post(f"{BASE}/vms", adopt_body(world, second), key())
    await world.engine.run_once()
    vms = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    assert len(vms) == 2

    queued = [(await act(world, vm, "start")).json() for vm in vms]
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold(request: CommandRequest) -> CommandResponse:
        started.set()
        await release.wait()
        return await answer_with(request, observed_state="running")

    world.agents.scripted = [hold]
    single = TaskEngine(
        world.local.services.database, world.agents, TaskEngineOptions(world.local.clock, interval=1, concurrency=1)
    )
    worker = asyncio.create_task(single.run_once())
    try:
        await asyncio.wait_for(started.wait(), 5)
        attempts = [(await task(world, item))["attempts"] for item in queued]
        assert sorted(attempts) == [0, 1]
    finally:
        release.set()
        await worker


async def test_active_command_renews_its_claim(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions, engine

    vm = await adopted(world)
    accepted = await act(world, vm, "start")
    started = asyncio.Event()
    release = asyncio.Event()
    renewed = asyncio.Event()
    second = TaskEngine(
        world.local.services.database, world.agents, TaskEngineOptions(world.local.clock, interval=1, concurrency=1)
    )
    original = world.engine._renew

    async def hold(request: CommandRequest) -> CommandResponse:
        started.set()
        await release.wait()
        return await answer_with(request, observed_state="running")

    from virtbyte_backend.workers.tasks.delivery import Delivery

    async def track(delivery: Delivery) -> bool:
        valid = await original(delivery)
        if started.is_set() and valid:
            renewed.set()
        return valid

    monkeypatch.setattr(world.engine, "_renew", track)
    monkeypatch.setattr(engine, "LEASE", timedelta(seconds=1))
    world.agents.scripted = [hold]
    worker = asyncio.create_task(world.engine.run_once())
    try:
        await asyncio.wait_for(started.wait(), 5)
        world.local.clock.advance(timedelta(milliseconds=700))
        await asyncio.wait_for(renewed.wait(), 5)
        world.local.clock.advance(timedelta(milliseconds=600))
        assert await second.run_once() == 0
    finally:
        release.set()
        await worker

    assert (await task(world, accepted.json()))["attempts"] == 1


async def test_dispatch_refills_a_free_slot_before_the_slow_task_finishes(world: World) -> None:
    from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions

    await adopted(world)
    for name in ("second", "third"):
        guest = await world.define(name)
        await world.local.post(f"{BASE}/vms", adopt_body(world, guest), key())

    await world.engine.run_once()
    vms = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    queued = [(await act(world, vm, "start")).json() for vm in vms]
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(request: CommandRequest) -> CommandResponse:
        started.set()
        await release.wait()
        return await answer_with(request, observed_state="running")

    async def fast(request: CommandRequest) -> CommandResponse:
        return await answer_with(request, observed_state="running")

    world.agents.scripted = [slow, fast, fast]
    engine = TaskEngine(
        world.local.services.database, world.agents, TaskEngineOptions(world.local.clock, interval=1, concurrency=2)
    )
    worker = asyncio.create_task(engine.run_once())
    try:
        await asyncio.wait_for(started.wait(), 2)
        async with asyncio.timeout(5):
            while True:
                statuses = [(await task(world, item))["status"] for item in queued]
                if statuses.count("SUCCEEDED") == 2:
                    break

                await asyncio.sleep(0.01)

        assert statuses.count("RUNNING") == 1
    finally:
        release.set()
        await worker
