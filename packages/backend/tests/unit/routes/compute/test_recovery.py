"""
Held tasks and the administrator's retry.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import LocalBackend
from sqlalchemy import select, update

from virtbyte_backend.domain.compute import MAX_ATTEMPTS
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_request import TaskRef
from virtbyte_backend.errors import NotAuthorizedError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import IdentityUser, OperationTask
from virtbyte_backend.schemas.compute import RetryRequest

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


async def current(world: World, vm: Json) -> Json:
    body: Json = (await world.local.browser.get(f"{BASE}/vms/{vm['id']}")).json()
    return body


async def held_start(world: World) -> tuple[Json, Json]:
    """
    Queue a start whose delivery always fails until the budget is spent.
    """
    vm = await adopted(world)
    accepted = (
        await world.local.post(
            f"{BASE}/vms/{vm['id']}/actions", {"operation": "start", "expected_generation": vm["generation"]}, key()
        )
    ).json()
    world.agents.scripted = [AgentError("down")] * MAX_ATTEMPTS
    async with world.local.services.database.transaction() as session:
        await session.execute(update(OperationTask).values(deadline=OperationTask.deadline + timedelta(days=1)))

    for _ in range(MAX_ATTEMPTS + 1):
        world.local.clock.advance(timedelta(seconds=61))
        await world.engine.run_once()
        accepted_task = (await world.local.browser.get(accepted["task_url"])).json()
        if accepted_task["requires_operator"]:
            break

    await world.report()
    return vm, accepted_task


async def test_a_spent_retry_budget_holds_the_task_and_keeps_the_vm_reserved(world: World) -> None:
    vm, held = await held_start(world)
    calls_when_held = len(world.agents.calls)

    world.local.clock.advance(timedelta(hours=1))
    await world.engine.run_once()
    vm_now = await current(world, vm)
    another = await world.local.post(
        f"{BASE}/vms/{vm['id']}/actions", {"operation": "shutdown", "expected_generation": vm_now["generation"]}, key()
    )

    assert (held["status"], held["stage"]) == ("WAITING", "operator_recovery_required")
    assert held["requires_operator"] is True
    assert held["attempts"] == MAX_ATTEMPTS
    assert "retry budget exhausted" in held["last_error"]
    assert len(world.agents.calls) == calls_when_held
    assert vm_now["active_task_id"] == held["id"]
    assert another.status_code == 409
    assert await world.libvirt.get_domain_state(world.guest) == 5


async def test_a_task_past_its_deadline_is_held_without_being_sent(world: World) -> None:
    vm = await adopted(world)
    accepted = (
        await world.local.post(
            f"{BASE}/vms/{vm['id']}/actions", {"operation": "start", "expected_generation": vm["generation"]}, key()
        )
    ).json()
    sent = len(world.agents.calls)

    world.local.clock.advance(timedelta(minutes=10))
    await world.engine.run_once()

    held = (await world.local.browser.get(accepted["task_url"])).json()
    assert held["requires_operator"] is True
    assert "deadline" in held["last_error"]
    assert len(world.agents.calls) == sent


async def retry(
    world: World, vm: Json, held: Json, *, generation: int | None = None, headers: dict[str, str] | None = None
) -> Any:
    return await world.local.post(
        f"{BASE}/tasks/{held['id']}/retry",
        {
            "expected_generation": generation or (await current(world, vm))["generation"],
            "reason": "disk restored and reviewed",
        },
        headers or key(),
    )


async def test_an_administrator_retry_supersedes_the_held_task_with_a_successor(world: World) -> None:
    vm, held = await held_start(world)
    before = await current(world, vm)

    response = await retry(world, vm, held)
    successor = (await world.local.browser.get(response.json()["task_url"])).json()
    original = (await world.local.browser.get(f"{BASE}/tasks/{held['id']}")).json()
    after = await current(world, vm)
    await world.engine.run_once()
    done = (await world.local.browser.get(response.json()["task_url"])).json()

    assert response.status_code == 202
    assert original["status"] == "SUPERSEDED"
    assert original["last_error"] == held["last_error"]
    assert (successor["retry_of"], successor["kind"]) == (held["id"], "start")
    assert successor["recovery_reason"] == "disk restored and reviewed"
    assert after["generation"] == before["generation"] + 1
    assert after["active_task_id"] == successor["id"]
    assert done["status"] == "SUCCEEDED"


async def test_a_retry_needs_the_current_generation_and_a_held_task(world: World) -> None:
    vm, held = await held_start(world)
    stale = await retry(world, vm, held, generation=1)
    first = await retry(world, vm, held)

    again = await retry(world, vm, held)

    assert stale.status_code == 409
    assert first.status_code == 202
    assert again.status_code == 409


async def test_a_task_that_is_not_held_cannot_be_retried(world: World) -> None:
    vm = await adopted(world)
    tasks = (await world.local.browser.get(f"{BASE}/tasks")).json()["items"]
    claim = tasks[0]

    response = await retry(world, vm, claim)

    assert response.status_code == 409


async def test_a_retried_request_with_the_same_key_returns_the_same_successor(world: World) -> None:
    vm, held = await held_start(world)
    headers = key()

    first = await retry(world, vm, held, headers=headers)
    again = await retry(world, vm, held, generation=1, headers=headers)

    assert again.status_code == 409
    replay = await world.local.post(
        f"{BASE}/tasks/{held['id']}/retry",
        {"expected_generation": (await current(world, vm))["generation"] - 1, "reason": "disk restored and reviewed"},
        headers,
    )
    assert replay.json()["task_id"] == first.json()["task_id"]
    assert replay.json()["replayed"] is True


async def test_concurrent_retries_create_exactly_one_successor(world: World) -> None:
    vm, held = await held_start(world)
    generation = (await current(world, vm))["generation"]

    responses = await asyncio.gather(*(retry(world, vm, held, generation=generation) for _ in range(5)))

    assert sorted(response.status_code for response in responses) == [202] + [409] * 4
    async with world.local.services.database.transaction() as session:
        successors = (await session.scalars(select(OperationTask).where(OperationTask.retry_of == held["id"]))).all()
    assert len(successors) == 1


async def test_a_demoted_administrator_cannot_retry(world: World) -> None:
    vm, held = await held_start(world)
    async with world.local.services.database.transaction() as session:
        user = IdentityUser(issuer="x", subject="y", display_name="Y", platform_admin=True)
        session.add(user)
    async with world.local.services.database.transaction() as session:
        await session.execute(update(IdentityUser).where(IdentityUser.id == user.id).values(platform_admin=False))

    with pytest.raises(NotAuthorizedError):
        await world.local.services.recovery.retry_held_task(
            TaskRef(PROJECT, held["id"]),
            body=RetryRequest(expected_generation=(await current(world, vm))["generation"], reason="because"),
            context=OperationContext(f"user:{user.id}", "t", str(uuid4())),
            actor_user_id=user.id,
        )


async def test_an_empty_reason_is_rejected(world: World) -> None:
    vm, held = await held_start(world)

    response = await world.local.post(
        f"{BASE}/tasks/{held['id']}/retry",
        {"expected_generation": (await current(world, vm))["generation"], "reason": ""},
        key(),
    )

    assert response.status_code == 422
