"""
Who may do what in a project, and isolation between projects.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, Backend, LocalBackend

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_VIEWER_ID

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"
VM = uuid4()


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def member(backend: Backend, subject: str, role_id: UUID | None) -> tuple[httpx.AsyncClient, dict[str, str]]:
    browser = backend.browser()
    await backend.sign_in(browser, subject=subject, name=subject)
    user = next(user for user in await backend.services.identity.list_users() if user.subject == subject)
    if role_id is not None:
        await backend.services.identity.set_member(user.id, PROJECT, MembershipAssignment(role_id), actor="t")

    token = (await browser.get("/auth/session")).json()["csrf_token"]
    return browser, {"x-csrf-token": token, "origin": ORIGIN, **key()}


async def test_roles_decide_who_can_read_operate_and_administer(backend: Backend) -> None:
    outsider, _ = await member(backend, "outsider", None)
    viewer, viewer_headers = await member(backend, "viewer", ROLE_VIEWER_ID)
    operator, operator_headers = await member(backend, "operator", ROLE_OPERATOR_ID)
    action = {"operation": "start", "expected_generation": 1}

    try:
        results = {
            "outsider reads": (await outsider.get(f"{BASE}/vms")).status_code,
            "viewer reads": (await viewer.get(f"{BASE}/vms")).status_code,
            "viewer acts": (
                await viewer.post(f"{BASE}/vms/{VM}/actions", json=action, headers=viewer_headers)
            ).status_code,
            "operator acts": (
                await operator.post(f"{BASE}/vms/{VM}/actions", json=action, headers=operator_headers)
            ).status_code,
            "operator adopts": (
                await operator.post(
                    f"{BASE}/vms",
                    json={"node_id": str(uuid4()), "libvirt_uuid": str(uuid4())},
                    headers=operator_headers,
                )
            ).status_code,
            "operator retries": (
                await operator.post(
                    f"{BASE}/tasks/{uuid4()}/retry",
                    json={"expected_generation": 1, "reason": "x"},
                    headers=operator_headers,
                )
            ).status_code,
        }
    finally:
        for browser in (outsider, viewer, operator):
            await browser.aclose()

    assert results == {
        "outsider reads": 404,
        "viewer reads": 200,
        "viewer acts": 403,
        # Allowed to act; there is simply no such VM.
        "operator acts": 404,
        "operator adopts": 403,
        "operator retries": 403,
    }


async def test_a_project_cannot_reach_another_projects_vms_or_tasks(world: World) -> None:
    other = (await world.local.post("/api/v1/projects", {"name": "Other"})).json()["id"]
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]
    task = (await world.local.browser.get(f"{BASE}/tasks")).json()["items"][0]
    foreign = f"/api/v1/projects/{other}"

    guessed_vm = await world.local.browser.get(f"{foreign}/vms/{vm['id']}")
    guessed_task = await world.local.browser.get(f"{foreign}/tasks/{task['id']}")
    acted = await world.local.post(
        f"{foreign}/vms/{vm['id']}/actions", {"operation": "start", "expected_generation": vm["generation"]}, key()
    )
    retried = await world.local.post(
        f"{foreign}/tasks/{task['id']}/retry", {"expected_generation": 1, "reason": "x"}, key()
    )
    listed = (await world.local.browser.get(f"{foreign}/vms")).json()

    assert [guessed_vm.status_code, guessed_task.status_code] == [404, 404]
    assert [acted.status_code, retried.status_code] == [404, 404]
    assert listed["items"] == []


async def test_vms_tasks_and_events_page_without_gaps_or_repeats(world: World) -> None:
    guests = [world.guest, *[await world.define(f"vm{n}") for n in range(3)]]
    for guest in guests:
        await world.local.post(f"{BASE}/vms", adopt_body(world, guest), key())

    async def walk(path: str, cursor: str) -> list[str]:
        seen: list[str] = []
        after: str | None = None
        while True:
            page: Json = (
                await world.local.browser.get(path, params={"limit": 2, **({cursor: after} if after else {})})
            ).json()
            seen.extend(item["id"] for item in page["items"])
            after = page.get(f"next_{cursor}")
            if after is None:
                return seen

    vms = await walk(f"{BASE}/vms", "after")
    tasks = await walk(f"{BASE}/tasks", "before")
    events = await walk(f"{BASE}/events", "before")

    assert len(vms) == len(set(vms)) == 4
    assert len(tasks) == len(set(tasks)) == 4
    assert len(events) == len(set(events)) == 4
    assert UUID(tasks[0]) > UUID(tasks[-1])
