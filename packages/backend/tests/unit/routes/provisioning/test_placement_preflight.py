"""
Pre-flight VM placement capacity and validation checks before save.
"""

import base64
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from harness import LocalBackend
from image_support import needs_sandbox, raw_image, ready_image
from provision_support import BASE, GIB, Cloud, build_cloud, key
from sqlalchemy import update

from virtbyte_backend.models import ImageVersion, Project

pytestmark = needs_sandbox

SSH_KEY = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()


@pytest.fixture
async def multi(imaged: LocalBackend, tmp_path: Path) -> AsyncIterator[Cloud]:
    cloud = await build_cloud(imaged, tmp_path, sites=2, memory=16 * GIB)
    yield cloud
    cloud.close()


async def test_placement_capacity_reports_headroom_after_reservations(cloud: Cloud) -> None:
    site = cloud.sites[0]

    before = (await cloud.local.browser.get(f"{BASE}/placement/capacity")).json()
    [node] = before["nodes"]
    [pool] = before["pools"]
    initial_vcpus = node["available_vcpus"]
    initial_free = pool["free_bytes"]

    provisioned = await cloud.local.post(
        f"{BASE}/provision",
        {
            "name": "cap-check",
            "vcpus": 2,
            "memory_mib": 1024,
            "disk_gib": 10,
            "storage_pool_id": str(site.pool_id),
            "network_id": str(site.network_id),
        },
        key(),
    )
    assert provisioned.status_code == 202

    after = (await cloud.local.browser.get(f"{BASE}/placement/capacity")).json()
    [node_after] = after["nodes"]
    [pool_after] = after["pools"]
    assert node_after["available_vcpus"] == initial_vcpus - 2
    assert node_after["reserved_vcpus"] >= 2
    assert pool_after["reserved_bytes"] == 10 * GIB
    assert pool_after["free_bytes"] == initial_free - 10 * GIB


async def test_preflight_catches_cpu_overcommit_and_quota_and_image_size(cloud: Cloud) -> None:
    site = cloud.sites[0]
    cap = (await cloud.local.browser.get(f"{BASE}/placement/capacity")).json()
    avail_vcpus = cap["nodes"][0]["available_vcpus"]
    pair = {"storage_pool_id": str(site.pool_id), "network_id": str(site.network_id)}

    too_many_cpus = await cloud.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "too-wide",
            "vcpus": avail_vcpus + 1,
            "memory_mib": 512,
            "disk_gib": 8,
            "candidates": [pair],
        },
    )
    assert too_many_cpus.status_code == 200
    body = too_many_cpus.json()
    assert body["ok"] is False
    assert body["candidates"][0]["fit"] is False
    assert "not enough CPUs on the node (no overcommit)" in body["candidates"][0]["reason"]

    fits = await cloud.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "fits-cleanly",
            "vcpus": max(1, avail_vcpus),
            "memory_mib": 512,
            "disk_gib": 8,
            "candidates": [pair],
        },
    )
    assert fits.status_code == 200
    assert fits.json()["ok"] is True
    assert fits.json()["candidates"][0]["fit"] is True

    cloud_init_blank = await cloud.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "blank-ci",
            "vcpus": 1,
            "memory_mib": 512,
            "disk_gib": 8,
            "cloud_init": {
                "hostname": "blank-ci",
                "username": "ubuntu",
                "ssh_authorized_keys": [SSH_KEY],
            },
            "candidates": [pair],
        },
    )
    assert cloud_init_blank.status_code == 200
    ci_body = cloud_init_blank.json()
    assert ci_body["ok"] is False
    assert "cloud-init needs an image that supports it" in ci_body["global_errors"]

    image = await ready_image(cloud.local, raw_image(1 << 20))
    async with cloud.local.services.database.transaction() as session:
        await session.execute(
            update(ImageVersion).where(ImageVersion.id == UUID(image["id"])).values(virtual_bytes=2 * GIB)
        )

    small_disk = await cloud.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "small-root",
            "vcpus": 1,
            "memory_mib": 512,
            "disk_gib": 1,
            "image_version_id": image["id"],
            "candidates": [pair],
        },
    )
    assert small_disk.status_code == 200
    small_body = small_disk.json()
    assert small_body["ok"] is False
    assert "the disk is smaller than the image" in small_body["global_errors"]

    async with cloud.local.services.database.transaction() as session:
        await session.execute(update(Project).values(max_vcpus=2))

    quota_over = await cloud.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "over-quota",
            "vcpus": 3,
            "memory_mib": 512,
            "disk_gib": 8,
            "candidates": [pair],
        },
    )
    assert quota_over.status_code == 200
    assert quota_over.json()["ok"] is False
    assert any("project quota exceeded" in err for err in quota_over.json()["global_errors"])


async def test_preflight_evaluates_multiple_candidates_and_host_load(multi: Cloud) -> None:
    site_a, site_b = multi.sites
    cap_before = (await multi.local.browser.get(f"{BASE}/placement/capacity")).json()
    max_cpus_a = next(n["logical_cpus"] for n in cap_before["nodes"] if n["id"] == str(site_a.node_id))

    await site_a.report(
        vms=[
            {
                "uuid": str(uuid4()),
                "name": "heavy-guest",
                "state": "running",
                "vcpus": max(1, max_cpus_a - 1),
                "memory_bytes": GIB,
            }
        ]
    )

    resp = await multi.local.post(
        f"{BASE}/placement/preflight",
        {
            "name": "multi-check",
            "vcpus": 2,
            "memory_mib": 1024,
            "disk_gib": 8,
            "candidates": [
                {"storage_pool_id": str(site_a.pool_id), "network_id": str(site_a.network_id)},
                {"storage_pool_id": str(site_b.pool_id), "network_id": str(site_b.network_id)},
            ],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    by_node = {item["node_id"]: item for item in data["candidates"]}
    assert by_node[str(site_a.node_id)]["fit"] is False
    assert "not enough CPUs on the node (no overcommit)" in by_node[str(site_a.node_id)]["reason"]
    assert by_node[str(site_b.node_id)]["fit"] is True
