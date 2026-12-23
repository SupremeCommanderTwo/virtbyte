"""
Offline snapshots: admission, delivery, reverting and deleting.
"""

import asyncio
from typing import Any

from image_support import needs_sandbox
from provision_support import BASE, Cloud, Json, key, request_body
from sqlalchemy import select

from virtbyte_backend.models import OperationTask
from virtbyte_contracts.commands import CommandOutcome, CommandResponse

pytestmark = needs_sandbox

MIB = 1 << 20


async def ready(cloud: Cloud, **changes: object) -> Json:
    response = await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0], **changes), key())
    assert response.status_code == 202, response.text
    await cloud.run()
    await cloud.sites[0].report()
    return await vm(cloud, response.json()["vm_id"])


async def vm(cloud: Cloud, vm_id: str) -> Json:
    page = (await cloud.local.browser.get(f"{BASE}/vms")).json()
    [found] = [item for item in page["items"] if item["id"] == vm_id]
    result: Json = found
    return result


async def act(cloud: Cloud, found: Json, path: str, body: Json, **headers: str) -> Any:
    return await cloud.local.post(
        f"{BASE}/vms/{found['id']}/{path}", {"expected_generation": found["generation"], **body}, headers or key()
    )


async def snapshots(cloud: Cloud, found: Json) -> list[Json]:
    items: list[Json] = (await cloud.local.browser.get(f"{BASE}/vms/{found['id']}/snapshots")).json()
    return items


async def finish(cloud: Cloud) -> None:
    await cloud.run()
    await cloud.sites[0].report()


async def take(cloud: Cloud, found: Json, name: str = "before upgrade") -> Json:
    response = await act(cloud, found, "snapshots", {"name": name})
    assert response.status_code == 202, response.text
    await finish(cloud)
    body: Json = response.json()
    return body


async def libvirt_names(cloud: Cloud, found: Json) -> list[str]:
    host = cloud.sites[0].hypervisor
    return [s.name for s in await host.list_domain_snapshots(found["libvirt_uuid"]) if s.name]


async def test_a_snapshot_is_queued_taken_and_listed(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=2, memory_mib=1024)

    response = await act(cloud, found, "snapshots", {"name": "before upgrade", "description": "d"})
    queued = await snapshots(cloud, found)
    await finish(cloud)
    done = await snapshots(cloud, found)

    assert response.status_code == 202
    assert [(s["state"], s["name"]) for s in queued] == [("CREATING", "before upgrade")]
    [snapshot] = done
    assert (snapshot["state"], snapshot["vcpus"], snapshot["memory_mib"]) == ("READY", 2, 1024)
    assert snapshot["description"] == "d"
    assert await libvirt_names(cloud, found) == [f"vbsnap-{snapshot['id']}"]
    task = (await cloud.local.browser.get(response.json()["task_url"])).json()
    assert (task["kind"], task["status"]) == ("snapshot_create", "SUCCEEDED")


async def test_creating_needs_a_stopped_vm_a_fresh_view_and_a_free_name(cloud: Cloud) -> None:
    found = await ready(cloud)
    await take(cloud, found)
    found = await vm(cloud, found["id"])

    stale = await cloud.local.post(
        f"{BASE}/vms/{found['id']}/snapshots", {"expected_generation": 1, "name": "x"}, key()
    )
    duplicate = await act(cloud, found, "snapshots", {"name": "BEFORE upgrade"})
    empty = await act(cloud, found, "snapshots", {"name": "  "})
    await cloud.sites[0].hypervisor.start_domain(found["libvirt_uuid"])
    await cloud.sites[0].report()
    running = await act(cloud, found, "snapshots", {"name": "while running"})

    assert stale.status_code == 409
    assert duplicate.status_code == 409 and "in use" in duplicate.json()["detail"]
    assert empty.status_code == 422
    assert running.status_code == 409 and "stopped" in running.json()["detail"]


async def test_a_vm_holds_a_bounded_number_of_snapshots(cloud: Cloud) -> None:
    found = await ready(cloud)
    for number in range(10):
        found = await vm(cloud, found["id"])
        await take(cloud, found, f"s{number}")
    found = await vm(cloud, found["id"])

    over = await act(cloud, found, "snapshots", {"name": "eleventh"})

    assert over.status_code == 409 and "most" in over.json()["detail"]
    assert len(await snapshots(cloud, found)) == 10


async def test_the_same_key_replays_and_concurrent_creates_let_one_win(cloud: Cloud) -> None:
    found = await ready(cloud)
    headers = key()

    first = await act(cloud, found, "snapshots", {"name": "one"}, **headers)
    again = await act(cloud, found, "snapshots", {"name": "one"}, **headers)
    await finish(cloud)
    found = await vm(cloud, found["id"])
    racers = await asyncio.gather(*(act(cloud, found, "snapshots", {"name": f"r{n}"}) for n in range(5)))

    assert first.json()["snapshot_id"] == again.json()["snapshot_id"]
    assert again.json()["replayed"] is True
    assert sorted(r.status_code for r in racers) == [202] + [409] * 4


async def test_reverting_restores_the_size_and_hardware_the_snapshot_recorded(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=2, memory_mib=1024)
    snapshot = await take(cloud, found)
    found = await vm(cloud, found["id"])
    await act(cloud, found, "configure", {"vcpus": 4, "memory_mib": 2048, "hardware": {"firmware": "efi", "rng": True}})
    await finish(cloud)
    found = await vm(cloud, found["id"])
    changed = (found["vcpus"], found["hardware"]["firmware"])

    wrong = await act(cloud, found, f"snapshots/{snapshot['snapshot_id']}/revert", {"confirmation_name": "nope"})
    response = await act(
        cloud, found, f"snapshots/{snapshot['snapshot_id']}/revert", {"confirmation_name": "before upgrade"}
    )
    during = await vm(cloud, found["id"])
    await finish(cloud)
    after = await vm(cloud, found["id"])

    assert changed == (4, "efi")
    assert wrong.status_code == 422
    assert response.status_code == 202
    assert (during["vcpus"], during["memory_bytes"]) == (4, 2048 * MIB)
    assert (after["vcpus"], after["memory_bytes"]) == (2, 1024 * MIB)
    assert after["hardware"]["firmware"] == "bios" and after["hardware"]["rng"] is False
    task = (await cloud.local.browser.get(response.json()["task_url"])).json()
    assert task["status"] == "SUCCEEDED"


async def test_reverting_to_a_larger_size_needs_room_on_the_node(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=6, memory_mib=2048)
    snapshot = await take(cloud, found)
    found = await vm(cloud, found["id"])
    await act(cloud, found, "configure", {"vcpus": 1, "memory_mib": 1024})
    await finish(cloud)
    await ready(cloud, name="neighbour", vcpus=6, memory_mib=1024)
    found = await vm(cloud, found["id"])

    response = await act(
        cloud, found, f"snapshots/{snapshot['snapshot_id']}/revert", {"confirmation_name": "before upgrade"}
    )

    assert response.status_code == 409 and "CPUs" in response.json()["detail"]


async def test_deleting_removes_the_snapshot_and_a_failed_delete_leaves_it_ready(cloud: Cloud) -> None:
    found = await ready(cloud)
    snapshot = await take(cloud, found, "keep")
    other = await vm(cloud, found["id"])
    second = await take(cloud, other, "drop")
    found = await vm(cloud, found["id"])

    response = await act(cloud, found, f"snapshots/{second['snapshot_id']}/delete", {})
    during = await snapshots(cloud, found)
    again = await act(cloud, found, f"snapshots/{second['snapshot_id']}/delete", {})
    await finish(cloud)
    found = await vm(cloud, found["id"])
    await act(cloud, found, f"snapshots/{snapshot['snapshot_id']}/delete", {})
    async with cloud.local.services.database.transaction() as session:
        command_id = (
            await session.scalars(
                select(OperationTask.command_id)
                .where(OperationTask.kind == "snapshot_delete")
                .order_by(OperationTask.id.desc())
            )
        ).first()
    cloud.fleet.scripted = [
        CommandResponse(
            command_id=command_id, outcome=CommandOutcome.FAILED, stage="unsupported", message="libvirt refused: nope"
        )
    ]
    await cloud.run()

    remaining = await snapshots(cloud, found)
    assert response.status_code == 202
    assert [s["state"] for s in during if s["name"] == "drop"] == ["DELETING"]
    assert again.status_code == 409
    assert [(s["name"], s["state"]) for s in remaining] == [("keep", "READY")]
    assert "refused" in remaining[0]["error"]


async def test_a_failed_creation_is_kept_as_failed_and_can_be_removed(cloud: Cloud) -> None:
    found = await ready(cloud)
    response = await act(cloud, found, "snapshots", {"name": "doomed"})
    async with cloud.local.services.database.transaction() as session:
        command_id = (
            await session.scalars(select(OperationTask.command_id).where(OperationTask.kind == "snapshot_create"))
        ).one()
    cloud.fleet.scripted = [
        CommandResponse(
            command_id=command_id,
            outcome=CommandOutcome.FAILED,
            stage="unsupported",
            message="libvirt refused: raw disk",
        )
    ]

    await cloud.run()
    failed = await snapshots(cloud, found)
    found = await vm(cloud, found["id"])
    removed = await act(cloud, found, f"snapshots/{response.json()['snapshot_id']}/delete", {})
    await finish(cloud)

    assert [(s["state"], "raw disk" in s["error"]) for s in failed] == [("FAILED", True)]
    assert removed.status_code == 202
    assert await snapshots(cloud, found) == []


async def test_deleting_the_vm_takes_its_snapshots_with_it(cloud: Cloud) -> None:
    found = await ready(cloud)
    await take(cloud, found)
    found = await vm(cloud, found["id"])

    await act(cloud, found, "delete", {"confirmation_name": "web-01", "disks": "retain"})
    await finish(cloud)

    assert await snapshots(cloud, found) == []
    assert await cloud.sites[0].hypervisor.list_domains() == []


async def test_snapshots_need_the_capability_and_platform_authority(cloud: Cloud) -> None:
    from virtbyte_backend.dependencies import current_principal
    from virtbyte_backend.domain.principals import Principal

    found = await ready(cloud)
    await cloud.sites[0].report(capabilities=["vm-actions-v1"])
    no_capability = await act(cloud, found, "snapshots", {"name": "x"})
    await cloud.sites[0].report()

    async def operator() -> Principal:
        return Principal(user_id=None, display_name="op", platform_admin=False)

    cloud.local.app.dependency_overrides[current_principal] = operator
    try:
        denied = await act(cloud, found, "snapshots", {"name": "x"})
    finally:
        cloud.local.app.dependency_overrides = {}

    assert no_capability.status_code == 409 and "vm-snapshot-v1" in no_capability.json()["detail"]
    assert denied.status_code == 403
