"""
Adoption: quota, ownership, idempotency and the claim task.
"""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import LocalBackend
from sqlalchemy import func, select

from virtbyte_backend.models import ManagedVm, OperationTask, Project

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def count(local: LocalBackend, model: type[ManagedVm | OperationTask]) -> int:
    async with local.services.database.transaction() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def set_quota(local: LocalBackend, **limits: int) -> None:
    async with local.services.database.transaction() as session:
        project = await session.get(Project, PROJECT)
        assert project is not None
        for name, value in limits.items():
            setattr(project, name, value)


async def test_adoption_queues_a_claim_and_the_engine_binds_the_guest(world: World) -> None:
    response = await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    accepted: Json = response.json()

    queued = (await world.local.browser.get(accepted["task_url"])).json()
    await world.engine.run_once()
    done = (await world.local.browser.get(accepted["task_url"])).json()
    vm = (await world.local.browser.get(f"{BASE}/vms/{accepted['vm_id']}")).json()

    assert response.status_code == 202
    assert (queued["kind"], queued["status"]) == ("claim", "PENDING")
    assert (done["status"], done["stage"]) == ("SUCCEEDED", "claimed")
    assert vm["adopted"] is True
    assert vm["name"] == "web"
    assert vm["observed_state"] == "stopped"
    assert vm["active_task_id"] is None


async def test_adoption_changes_no_guest_power(world: World) -> None:
    await world.libvirt.start_domain(world.guest)
    await world.report()

    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()

    assert await world.libvirt.get_domain_state(world.guest) == 1


async def test_a_repeated_key_returns_the_same_task_and_a_changed_body_conflicts(world: World) -> None:
    headers = key()
    other = await world.define("db")

    first = await world.local.post(f"{BASE}/vms", adopt_body(world), headers)
    again = await world.local.post(f"{BASE}/vms", adopt_body(world), headers)
    changed = await world.local.post(f"{BASE}/vms", adopt_body(world, other), headers)

    assert first.json()["task_id"] == again.json()["task_id"]
    assert (first.json()["replayed"], again.json()["replayed"]) == (False, True)
    assert changed.status_code == 409
    assert await count(world.local, ManagedVm) == 1


async def test_concurrent_retries_of_one_key_create_one_vm_and_one_task(world: World) -> None:
    headers = key()

    responses = await asyncio.gather(*(world.local.post(f"{BASE}/vms", adopt_body(world), headers) for _ in range(6)))

    assert {response.status_code for response in responses} == {202}
    assert len({response.json()["task_id"] for response in responses}) == 1
    assert await count(world.local, ManagedVm) == 1


async def test_a_missing_key_is_rejected(world: World) -> None:
    response = await world.local.post(f"{BASE}/vms", adopt_body(world))

    assert response.status_code == 422


async def test_a_guest_can_belong_to_only_one_managed_vm(world: World) -> None:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())

    second = await world.local.post(f"{BASE}/vms", adopt_body(world), key())

    assert second.status_code == 409
    assert "already managed" in second.json()["detail"]


async def test_an_unreported_guest_or_unknown_node_is_refused(world: World) -> None:
    unknown_guest = await world.local.post(f"{BASE}/vms", adopt_body(world, uuid4()), key())
    unknown_node = await world.local.post(f"{BASE}/vms", {**adopt_body(world), "node_id": str(uuid4())}, key())

    assert unknown_guest.status_code == 404
    assert unknown_node.status_code == 409


async def test_a_node_without_the_capability_or_contact_cannot_adopt(world: World) -> None:
    await world.report(capabilities=False)
    refused = await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.report()
    world.local.clock.advance(world.local.services.nodes.policy.offline_after * 2)
    silent = await world.local.post(f"{BASE}/vms", adopt_body(world), key())

    assert refused.status_code == silent.status_code == 409
    assert "guest actions" in refused.json()["detail"]
    assert "offline" in silent.json()["detail"]


@pytest.mark.parametrize(
    ("limit", "name"), [("max_vms", "vms"), ("max_vcpus", "vcpus"), ("max_memory_bytes", "memory")]
)
async def test_each_quota_limit_blocks_adoption(world: World, limit: str, name: str) -> None:
    await set_quota(world.local, **{limit: 0 if limit == "max_vms" else 1})

    response = await world.local.post(f"{BASE}/vms", adopt_body(world), key())

    assert response.status_code == 409
    assert name in response.json()["detail"]
    assert await count(world.local, ManagedVm) == 0


async def test_concurrent_adoptions_cannot_overspend_a_quota(world: World) -> None:
    guests = [await world.define(f"vm{n}") for n in range(4)]
    await set_quota(world.local, max_vms=2)

    responses = await asyncio.gather(
        *(world.local.post(f"{BASE}/vms", adopt_body(world, guest), key()) for guest in [world.guest, *guests])
    )

    codes = sorted(response.status_code for response in responses)
    assert codes == [202, 202, 409, 409, 409]
    assert await count(world.local, ManagedVm) == 2


async def test_a_failed_claim_keeps_the_reservation(world: World) -> None:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.libvirt.undefine_domain(world.guest)

    await world.engine.run_once()

    task = (await world.local.browser.get(f"{BASE}/tasks")).json()["items"][0]
    usage = (await world.local.browser.get(f"{BASE}/usage")).json()
    vms = (await world.local.browser.get(f"{BASE}/vms")).json()["items"]
    assert (task["status"], task["stage"]) == ("FAILED", "missing")
    assert usage["used_vms"] == 1
    assert vms[0]["adopted"] is False


async def test_usage_and_the_event_log_describe_the_adoption(world: World) -> None:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()

    usage = (await world.local.browser.get(f"{BASE}/usage")).json()
    events = (await world.local.browser.get(f"{BASE}/events")).json()["items"]

    assert (usage["used_vms"], usage["used_vcpus"], usage["used_memory_bytes"]) == (1, 2, 512 * (1 << 20))
    assert [event["action"] for event in events] == ["task.succeeded", "vm.adopt"]
    assert events[0]["actor"].startswith("agent:")
    assert events[1]["actor"] == "local-operator"


async def test_adoption_needs_csrf_and_a_project(world: World) -> None:
    refused = await world.local.browser.post(f"{BASE}/vms", json=adopt_body(world), headers=key())
    missing = await world.local.post(f"/api/v1/projects/{UUID(int=5)}/vms", adopt_body(world), key())

    assert refused.status_code == 403
    assert missing.status_code == 404
