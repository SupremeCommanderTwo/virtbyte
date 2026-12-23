"""
Provisioning: reservation, delivery to the agent, refusals and recovery.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from image_support import needs_sandbox, raw_image, ready_image
from provision_support import BASE, GIB, Cloud, Json, build_cloud, key, request_body
from sqlalchemy import func, select

from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import ManagedVm, NetworkPort, OperationTask, VirtualDisk
from virtbyte_contracts.commands import CommandOutcome, CommandResponse

pytestmark = needs_sandbox


async def provision(cloud: Cloud, **changes: object) -> Any:
    return await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0], **changes), key())


async def task(cloud: Cloud, accepted: Json) -> Json:
    body: Json = (await cloud.local.browser.get(accepted["task_url"])).json()
    return body


async def vms(cloud: Cloud) -> list[Json]:
    page = (await cloud.local.browser.get(f"{BASE}/vms")).json()
    items: list[Json] = page["items"]
    return items


async def count(cloud: Cloud, model: type[ManagedVm | VirtualDisk | NetworkPort]) -> int:
    async with cloud.local.services.database.transaction() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_a_blank_vm_is_reserved_provisioned_and_left_stopped(cloud: Cloud) -> None:
    site = cloud.sites[0]

    response = await provision(cloud)
    queued = await task(cloud, response.json())
    await cloud.run()
    done = await task(cloud, response.json())

    assert response.status_code == 202
    assert queued["status"] == "PENDING" and queued["kind"] == "provision"
    assert (done["status"], done["stage"], done["observed_state"]) == ("SUCCEEDED", "defined", "stopped")
    [vm] = await vms(cloud)
    assert vm["adopted"] is True and vm["name"] == "web-01"
    assert vm["desired_power"] == "unchanged"
    [domain] = await site.hypervisor.list_domains()
    assert domain.name == "web-01"
    disks = (await cloud.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert [(d["state"], d["capacity_bytes"]) for d in disks] == [("READY", 8 * GIB)]
    assert disks[0]["image_version_id"] is None


async def test_the_new_vm_can_then_be_started_like_any_other(cloud: Cloud) -> None:
    accepted = (await provision(cloud)).json()
    await cloud.run()
    vm = (await vms(cloud))[0]

    started = await cloud.local.post(
        f"{BASE}/vms/{vm['id']}/actions", {"operation": "start", "expected_generation": vm["generation"]}, key()
    )

    assert accepted["vm_id"] == vm["id"]
    assert started.status_code == 202


async def test_an_image_is_sent_once_and_the_volume_is_filled_from_it(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())

    first = await provision(cloud, image_version_id=image["id"], name="a")
    await cloud.run()
    second = await provision(cloud, image_version_id=image["id"], name="b")
    await cloud.run()

    site = cloud.sites[0]
    assert (await task(cloud, first.json()))["status"] == "SUCCEEDED"
    assert (await task(cloud, second.json()))["status"] == "SUCCEEDED"
    assert cloud.fleet.sent_images == [image["sha256"], image["sha256"]]
    assert len(site.hypervisor.uploaded) == 2
    disks = (await cloud.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert {d["image_version_id"] for d in disks} == {image["id"]}


async def test_a_template_supplies_the_image_and_the_sizes_unless_overridden(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())
    template = (
        await cloud.local.post(
            f"{BASE}/templates",
            {"name": "t", "image_version_id": image["id"], "vcpus": 3, "memory_mib": 2048, "disk_gib": 12},
        )
    ).json()
    site = cloud.sites[0]
    base = {
        "name": "n",
        "storage_pool_id": str(site.pool_id),
        "network_id": str(site.network_id),
        "template_id": template["id"],
    }

    inherited = await cloud.local.post(f"{BASE}/provision", base, key())
    overridden = await cloud.local.post(
        f"{BASE}/provision",
        {**base, "name": "o", "vcpus": 1, "memory_mib": 512, "disk_gib": 9, "override_template_sizes": True},
        key(),
    )

    assert inherited.status_code == overridden.status_code == 202
    listed = {vm["name"]: vm for vm in await vms(cloud)}
    assert (listed["n"]["vcpus"], listed["n"]["memory_bytes"]) == (3, 2048 * (1 << 20))
    assert (listed["o"]["vcpus"], listed["o"]["memory_bytes"]) == (1, 512 * (1 << 20))
    disks = (await cloud.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert sorted(d["capacity_bytes"] for d in disks) == [9 * GIB, 12 * GIB]


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "../escape"},
        {"name": "has space"},
        {"vcpus": 0},
        {"memory_mib": 63},
        {"disk_gib": 1025},
        {"domain_xml": "<domain/>"},
        {"image_version_id": str(uuid4()), "template_id": str(uuid4())},
    ],
)
async def test_malformed_requests_are_rejected(cloud: Cloud, bad: Json) -> None:
    response = await provision(cloud, **bad)

    assert response.status_code == 422
    assert await count(cloud, ManagedVm) == 0


async def test_a_pool_and_network_on_different_nodes_are_refused(
    imaged: Any, tmp_path: Path, clouds: list[Cloud]
) -> None:
    cloud = await build_cloud(imaged, tmp_path, sites=2)
    clouds.append(cloud)
    first, second = cloud.sites

    response = await cloud.local.post(
        f"{BASE}/provision", request_body(first, network_id=str(second.network_id)), key()
    )
    unknown = await provision(cloud, storage_pool_id=str(uuid4()))

    assert response.status_code == unknown.status_code == 422
    assert await count(cloud, ManagedVm) == 0


async def test_an_image_must_be_ready_in_this_project_and_fit_the_disk(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image(1 << 20))

    unknown = await provision(cloud, image_version_id=str(uuid4()))
    fits = await provision(cloud, image_version_id=image["id"], disk_gib=1)

    assert unknown.status_code == 422
    assert fits.status_code == 202


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("maintenance", "maintenance"),
        ("no_capability", "provisioning"),
        ("no_kvm", "KVM"),
        ("stale", "not online"),
        ("too_much_memory", "memory"),
        ("too_many_cpus", "CPUs"),
        ("too_big_disk", "space"),
    ],
)
async def test_a_node_that_cannot_take_the_vm_gives_a_specific_refusal(cloud: Cloud, setup: str, reason: str) -> None:
    site = cloud.sites[0]
    changes: dict[str, object] = {}
    if setup == "maintenance":
        await cloud.local.post(
            f"/api/v1/nodes/{site.node_id}/maintenance", {"enabled": True, "reason": "patching", "expected_version": 0}
        )
    elif setup == "no_capability":
        await site.report(capabilities=["vm-actions-v1"])
    elif setup == "no_kvm":
        await site.report(kvm=False)
    elif setup == "stale":
        cloud.local.clock.advance(timedelta(minutes=5))
    elif setup == "too_much_memory":
        changes["memory_mib"] = 16 * 1024
    elif setup == "too_many_cpus":
        changes["vcpus"] = 9
    else:
        changes["disk_gib"] = 101

    response = await provision(cloud, **changes)

    assert response.status_code == 409
    assert reason in response.json()["detail"]
    assert await count(cloud, ManagedVm) == 0


async def test_a_name_already_used_on_the_node_is_refused_even_by_a_foreign_guest(cloud: Cloud) -> None:
    site = cloud.sites[0]
    await site.report(
        vms=[{"uuid": str(uuid4()), "name": "web-01", "state": "running", "vcpus": 1, "memory_bytes": 1 << 20}]
    )

    response = await provision(cloud)

    assert response.status_code == 409
    assert "name" in response.json()["detail"]


async def test_unmanaged_guests_and_stopped_vms_keep_consuming_capacity(cloud: Cloud) -> None:
    site = cloud.sites[0]
    await site.report(
        vms=[{"uuid": str(uuid4()), "name": "foreign", "state": "stopped", "vcpus": 6, "memory_bytes": 8 * GIB}]
    )

    fits = await provision(cloud, vcpus=2, memory_mib=1024)
    await cloud.run()
    await site.report(vms=[])
    too_many = await provision(cloud, name="b", vcpus=7)

    assert fits.status_code == 202
    assert too_many.status_code == 409


async def test_concurrent_requests_cannot_overbook_a_node(imaged: Any, tmp_path: Path, clouds: list[Cloud]) -> None:
    cloud = await build_cloud(imaged, tmp_path, cpus=4, memory=8 * GIB)
    clouds.append(cloud)
    site = cloud.sites[0]

    responses = await asyncio.gather(
        *(
            cloud.local.post(f"{BASE}/provision", request_body(site, name=f"vm{n}", vcpus=2, memory_mib=3072), key())
            for n in range(6)
        )
    )

    codes = sorted(response.status_code for response in responses)
    assert codes == [202, 202] + [409] * 4
    assert await count(cloud, ManagedVm) == 2
    assert await count(cloud, VirtualDisk) == await count(cloud, NetworkPort) == 2


async def test_each_quota_limit_and_the_idempotency_key_are_enforced(cloud: Cloud) -> None:
    headers = key()
    body = request_body(cloud.sites[0])

    first = await cloud.local.post(f"{BASE}/provision", body, headers)
    again = await cloud.local.post(f"{BASE}/provision", body, headers)
    changed = await cloud.local.post(f"{BASE}/provision", {**body, "vcpus": 3}, headers)
    missing = await cloud.local.post(f"{BASE}/provision", body)

    assert first.json()["task_id"] == again.json()["task_id"]
    assert again.json()["replayed"] is True
    assert changed.status_code == 409
    assert missing.status_code == 422
    assert await count(cloud, ManagedVm) == 1


async def test_a_failed_provision_keeps_every_reservation_for_diagnosis(cloud: Cloud) -> None:
    accepted = (await provision(cloud)).json()
    async with cloud.local.services.database.transaction() as session:
        queued = await session.get_one(OperationTask, UUID(accepted["task_id"]))
    cloud.fleet.scripted = [
        CommandResponse(
            command_id=queued.command_id,
            outcome=CommandOutcome.FAILED,
            stage="mismatch",
            message="a domain with this UUID exists with a different configuration",
        )
    ]

    await cloud.run()

    assert (await task(cloud, accepted))["status"] == "FAILED"
    disks = (await cloud.local.browser.get(f"{BASE}/disks")).json()["items"]
    assert [d["state"] for d in disks] == ["RECOVERY_REQUIRED"]
    assert await count(cloud, ManagedVm) == 1
    usage = (await cloud.local.browser.get(f"{BASE}/usage")).json()
    assert usage["used_vms"] == 1


async def test_a_missing_image_on_the_agent_is_retried_and_succeeds(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())
    accepted = (await provision(cloud, image_version_id=image["id"])).json()
    site = cloud.sites[0]
    cloud.fleet.scripted = [AgentError("down")]

    await cloud.run()
    waiting = await task(cloud, accepted)
    cloud.local.clock.advance(timedelta(seconds=10))
    await site.report()
    await cloud.run()

    assert waiting["status"] == "WAITING"
    assert (await task(cloud, accepted))["status"] == "SUCCEEDED"


async def test_maintenance_holds_a_queued_provision_but_not_for_ever(cloud: Cloud) -> None:
    accepted = (await provision(cloud)).json()
    site = cloud.sites[0]
    await cloud.local.post(
        f"/api/v1/nodes/{site.node_id}/maintenance", {"enabled": True, "reason": "patching", "expected_version": 0}
    )

    await cloud.run()
    held = await task(cloud, accepted)
    await cloud.local.post(
        f"/api/v1/nodes/{site.node_id}/maintenance", {"enabled": False, "reason": None, "expected_version": 1}
    )
    await cloud.run()

    assert (held["status"], held["attempts"]) == ("PENDING", 0)
    assert (await task(cloud, accepted))["status"] == "SUCCEEDED"


async def test_a_provisioning_task_cannot_be_retried_by_the_start_shutdown_api(cloud: Cloud) -> None:
    accepted = (await provision(cloud)).json()

    response = await cloud.local.post(
        f"{BASE}/tasks/{accepted['task_id']}/retry", {"expected_generation": 1, "reason": "x"}, key()
    )

    assert response.status_code == 409


async def test_disks_page_and_stay_inside_their_project(cloud: Cloud) -> None:
    for number in range(3):
        await provision(cloud, name=f"d{number}", memory_mib=512, disk_gib=1)
    other = (await cloud.local.post("/api/v1/projects", {"name": "Other"})).json()["id"]

    first = (await cloud.local.browser.get(f"{BASE}/disks", params={"limit": 2})).json()
    rest = (await cloud.local.browser.get(f"{BASE}/disks", params={"limit": 2, "after": first["next_after"]})).json()
    foreign = (await cloud.local.browser.get(f"/api/v1/projects/{other}/disks")).json()

    assert len(first["items"]) + len(rest["items"]) == 3
    assert foreign["items"] == []
