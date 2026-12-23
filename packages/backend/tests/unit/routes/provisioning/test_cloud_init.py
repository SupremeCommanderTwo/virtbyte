"""
Cloud-init seed media and extra data disks at creation.
"""

import base64
from typing import Any

from image_support import needs_sandbox, raw_image, ready_image
from provision_support import BASE, GIB, Cloud, Json, key, request_body

pytestmark = needs_sandbox

MIB = 1 << 20
KEY = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
CLOUD_INIT = {"hostname": "guest-01", "username": "ops", "ssh_authorized_keys": [KEY]}


async def disks(cloud: Cloud) -> list[Json]:
    page = (await cloud.local.browser.get(f"{BASE}/disks")).json()
    items: list[Json] = page["items"]
    return items


async def create(cloud: Cloud, **changes: object) -> Any:
    return await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0], **changes), key())


async def test_a_configured_vm_gets_root_data_and_seed_disks_all_ready(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())

    response = await create(
        cloud, image_version_id=image["id"], cloud_init=CLOUD_INIT, data_disks=[{"size_gib": 5}, {"size_gib": 6}]
    )
    await cloud.run()

    listed = await disks(cloud)
    assert response.status_code == 202
    assert sorted((d["role"], d["slot"], d["capacity_bytes"]) for d in listed) == [
        ("cloud_init", 0, MIB),
        ("data", 1, 5 * GIB),
        ("data", 2, 6 * GIB),
        ("root", 0, 8 * GIB),
    ]
    assert {d["state"] for d in listed} == {"READY"}
    [(vm_id, settings)] = cloud.fleet.seeds.built
    assert settings.hostname == "guest-01" and str(vm_id) == response.json()["vm_id"]
    [domain] = await cloud.sites[0].hypervisor.list_domains()
    targets = {d.target.dev for d in domain.devices.disks}  # type: ignore[union-attr]
    assert targets == {"vda", "vdb", "vdc", "sdy", "sdz"}


async def test_data_disks_work_without_cloud_init_on_a_blank_root(cloud: Cloud) -> None:
    response = await create(cloud, data_disks=[{"size_gib": 3}])
    await cloud.run()

    assert response.status_code == 202
    assert sorted(d["role"] for d in await disks(cloud)) == ["data", "root"]
    assert cloud.fleet.seeds.built == []


async def test_every_disk_and_the_seed_count_against_the_pool(cloud: Cloud) -> None:
    site = cloud.sites[0]
    image = await ready_image(cloud.local, raw_image())
    wanted = {"image_version_id": image["id"], "disk_gib": 8, "data_disks": [{"size_gib": 20}]}
    await site.report()
    site.pool_free = 28 * GIB + MIB - 1
    await site.report()

    short = await create(cloud, **wanted, cloud_init=CLOUD_INIT)
    site.pool_free = 28 * GIB + MIB
    await site.report()
    exact = await create(cloud, **wanted, cloud_init=CLOUD_INIT)

    assert short.status_code == 409 and "space" in short.json()["detail"]
    assert exact.status_code == 202


async def test_a_node_whose_agent_cannot_build_media_is_refused_or_skipped(cloud: Cloud) -> None:
    site = cloud.sites[0]
    image = await ready_image(cloud.local, raw_image())
    await site.report(capabilities=["vm-actions-v1", "vm-provision-v1", "vm-image-v1"])

    response = await create(cloud, image_version_id=image["id"], cloud_init=CLOUD_INIT)
    plain = await create(cloud, image_version_id=image["id"], name="plain")

    assert response.status_code == 409
    assert "cloud-init" in response.json()["detail"]
    assert plain.status_code == 202


async def test_cloud_init_needs_an_image_and_valid_typed_settings(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())
    bad_settings = [
        {**CLOUD_INIT, "hostname": "Bad_Name"},
        {**CLOUD_INIT, "username": "root!"},
        {**CLOUD_INIT, "ssh_authorized_keys": []},
        {**CLOUD_INIT, "ssh_authorized_keys": [f'command="id" {KEY}']},
        {**CLOUD_INIT, "ssh_authorized_keys": [KEY] * 9},
        {**CLOUD_INIT, "password": "hunter2"},
        {**CLOUD_INIT, "user_data": "#!/bin/sh"},
    ]

    blank = await create(cloud, cloud_init=CLOUD_INIT)
    rejected = [await create(cloud, image_version_id=image["id"], cloud_init=bad) for bad in bad_settings]
    too_many = await create(cloud, data_disks=[{"size_gib": 1}] * 8)

    assert blank.status_code == 422
    assert [r.status_code for r in rejected] == [422] * len(bad_settings)
    assert too_many.status_code == 422
    assert await disks(cloud) == []


async def test_a_template_can_be_configured_per_vm(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())
    template = (
        await cloud.local.post(
            f"{BASE}/templates",
            {"name": "t", "image_version_id": image["id"], "vcpus": 2, "memory_mib": 1024, "disk_gib": 8},
        )
    ).json()
    site = cloud.sites[0]

    response = await cloud.local.post(
        f"{BASE}/provision",
        {
            "name": "from-template",
            "storage_pool_id": str(site.pool_id),
            "network_id": str(site.network_id),
            "template_id": template["id"],
            "cloud_init": CLOUD_INIT,
        },
        key(),
    )
    await cloud.run()

    assert response.status_code == 202
    assert {d["role"] for d in await disks(cloud)} == {"root", "cloud_init"}


async def test_changed_settings_under_one_key_conflict(cloud: Cloud) -> None:
    image = await ready_image(cloud.local, raw_image())
    headers = key()
    body = request_body(cloud.sites[0], image_version_id=image["id"], cloud_init=CLOUD_INIT)

    first = await cloud.local.post(f"{BASE}/provision", body, headers)
    again = await cloud.local.post(f"{BASE}/provision", body, headers)
    changed = await cloud.local.post(
        f"{BASE}/provision", {**body, "cloud_init": {**CLOUD_INIT, "hostname": "other"}}, headers
    )

    assert first.json()["task_id"] == again.json()["task_id"]
    assert changed.status_code == 409
    assert len(await disks(cloud)) == 2


async def test_a_failed_provision_keeps_all_disks_reserved_for_recovery(cloud: Cloud) -> None:
    from virtbyte_backend.integrations.agent import AgentError

    image = await ready_image(cloud.local, raw_image())
    await create(cloud, image_version_id=image["id"], cloud_init=CLOUD_INIT)
    cloud.fleet.scripted = [AgentError("down")]

    await cloud.run()

    assert {d["state"] for d in await disks(cloud)} == {"RESERVED"}
    assert len(await disks(cloud)) == 2
