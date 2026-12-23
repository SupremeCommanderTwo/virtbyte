"""
Tests for vSphere Content Libraries, subscribed feed sync/import, and OS Customization Specs.
"""

import base64
import hashlib
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from uuid import UUID

import pytest
from compute_support import HOST, PROJECT, World, build_world, key
from fastapi import Depends
from harness import ORIGIN, LocalBackend
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.dependencies import (
    get_clock,
    get_db_session,
    get_image_store,
    get_library_service,
)
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.libraries import render_hostname
from virtbyte_backend.errors import ContentLibrarySyncError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import OperationTask
from virtbyte_backend.services.libraries import LibraryService
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_contracts.agent import (
    CAPABILITY_CLOUD_INIT,
    CAPABILITY_CONFIGURE,
    CAPABILITY_IMAGES,
    CAPABILITY_PROVISIONING,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.observation import NodeObservation

BASE = f"/api/v1/projects/{PROJECT}"
POOL_UUID = UUID("11111111-1111-1111-1111-111111111111")
NET_UUID = UUID("22222222-2222-2222-2222-222222222222")
SSH_KEY = (
    "ssh-ed25519 "
    + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
    + " ops@example"
)


class _StubFeedFetcher:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self._payloads = payloads

    async def get_bytes(self, url: str, *, max_bytes: int) -> bytes:
        if url not in self._payloads:
            raise ContentLibrarySyncError(f"missing feed URL: {url}")

        data = self._payloads[url]
        if len(data) > max_bytes:
            raise ContentLibrarySyncError("payload exceeds limit")

        return data


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]

    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


def test_render_hostname_normalizes_pattern_and_vm_name() -> None:
    assert render_hostname("web-{name}", "API_Worker.01") == "web-api-worker-01"
    assert render_hostname("---", "---") == "vm"


async def test_content_libraries_sync_import_and_customization_specs_end_to_end(world: World, tmp_path: Path) -> None:
    headers = await _csrf(world.local)
    img_bytes = b"QCOW2-DEMO-IMAGE" * 32
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    iso_sha = hashlib.sha256(b"ISO-INSTALLER").hexdigest()

    feed_url = "https://catalog.example.com/virtbyte-library.json"
    img_url = "https://catalog.example.com/ubuntu-24.04.qcow2"
    manifest = json.dumps(
        {
            "format_version": 1,
            "items": [
                {
                    "name": "ubuntu-24.04",
                    "item_type": "qcow2",
                    "version": "24.04.1",
                    "os_family": "ubuntu",
                    "sha256": img_sha,
                    "file_bytes": len(img_bytes),
                    "virtual_bytes": 10 * (1 << 30),
                    "source_url": img_url,
                },
                {
                    "name": "rocky-9-netinst",
                    "item_type": "iso",
                    "version": "9.5",
                    "os_family": "rocky",
                    "sha256": iso_sha,
                    "file_bytes": len(b"ISO-INSTALLER"),
                },
            ],
        }
    ).encode()

    fetcher = _StubFeedFetcher({feed_url: manifest, img_url: img_bytes})
    store = ImageStore(tmp_path / "imgstore")

    def override_library_service(
        session: Annotated[AsyncSession, Depends(get_db_session)],
        clock: Annotated[Clock, Depends(get_clock)],
        _: Annotated[ImageStore | None, Depends(get_image_store)],
    ) -> LibraryService:
        return LibraryService(session, StorageRuntime(clock, store=store), feed_fetcher=fetcher)

    world.local.app.dependency_overrides[get_library_service] = override_library_service
    try:
        # 1) Create a subscribed library (reject non-HTTPS URLs)
        bad_lib = await world.local.browser.post(
            f"{BASE}/content-libraries",
            headers=headers,
            json={
                "name": "bad-http",
                "library_type": "subscribed",
                "subscription_url": "http://insecure.example.com/feed.json",
            },
        )
        assert bad_lib.status_code == 422

        lib_resp = await world.local.browser.post(
            f"{BASE}/content-libraries",
            headers=headers,
            json={
                "name": "official-linux",
                "library_type": "subscribed",
                "subscription_url": feed_url,
                "auto_sync": True,
                "description": "Approved Linux catalog",
            },
        )
        assert lib_resp.status_code == 201, lib_resp.text
        lib_id = lib_resp.json()["id"]

        # 2) Sync remote manifest and verify idempotent re-sync
        sync_one = await world.local.browser.post(f"{BASE}/content-libraries/{lib_id}/sync", headers=headers)
        assert sync_one.status_code == 200, sync_one.text
        assert sync_one.json()["added_count"] == 2
        assert sync_one.json()["library"]["sync_status"] == "synced"

        sync_two = await world.local.browser.post(f"{BASE}/content-libraries/{lib_id}/sync", headers=headers)
        assert sync_two.status_code == 200
        assert sync_two.json()["added_count"] == 0 and sync_two.json()["updated_count"] == 2

        items = (await world.local.browser.get(f"{BASE}/content-libraries/{lib_id}/items")).json()
        assert len(items) == 2
        qcow_item = next(it for it in items if it["item_type"] == "qcow2")
        iso_item = next(it for it in items if it["item_type"] == "iso")

        # 3) Import qcow2 item with verified download into ImageStore + import ISO item
        img_import = await world.local.browser.post(
            f"{BASE}/content-libraries/{lib_id}/items/{qcow_item['id']}/import",
            headers=headers,
            json={"download_from_source": True},
        )
        assert img_import.status_code == 201, img_import.text
        img_data = img_import.json()
        assert img_data["target_kind"] == "image" and img_data["verified_download"] is True
        published_image_id = img_data["target_id"]

        iso_import = await world.local.browser.post(
            f"{BASE}/content-libraries/{lib_id}/items/{iso_item['id']}/import",
            headers=headers,
            json={},
        )
        assert iso_import.status_code == 201, iso_import.text
        assert iso_import.json()["target_kind"] == "iso"

        # 4) Create OS Customization Spec, update it, and preview Cloud-Init output
        spec_resp = await world.local.browser.post(
            f"{BASE}/customization-specs",
            headers=headers,
            json={
                "name": "prod-ubuntu",
                "os_family": "linux",
                "hostname_pattern": "app-{name}",
                "username": "ops",
                "ssh_authorized_keys": [SSH_KEY],
                "timezone": "Europe/Berlin",
                "dns_domain": "corp.internal",
                "ntp_servers": ["ntp.corp.internal"],
                "dhcp4": False,
                "ipv4_cidr": "10.20.0.15/24",
                "gateway4": "10.20.0.1",
                "nameservers": ["1.1.1.1"],
                "packages": ["qemu-guest-agent"],
            },
        )
        assert spec_resp.status_code == 201, spec_resp.text
        spec_id = spec_resp.json()["id"]

        patched = await world.local.browser.patch(
            f"{BASE}/customization-specs/{spec_id}",
            headers=headers,
            json={"timezone": "UTC"},
        )
        assert patched.status_code == 200 and patched.json()["timezone"] == "UTC"

        preview = await world.local.browser.post(
            f"{BASE}/customization-specs/{spec_id}/preview",
            headers=headers,
            json={"vm_name": "Web_01"},
        )
        assert preview.status_code == 200, preview.text
        ci_preview = preview.json()["cloud_init"]
        assert ci_preview["hostname"] == "app-web-01"
        assert ci_preview["timezone"] == "UTC"
        assert ci_preview["dns_domain"] == "corp.internal"
        assert ci_preview["network"]["addresses"] == ["10.20.0.15/24"]

        # 5) Provision VM using imported image + customization_spec_id
        obs = NodeObservation.model_validate(
            {
                "collected_at_unix_ms": int(time.time() * 1000),
                "capabilities": [
                    CAPABILITY_VM_ACTIONS,
                    CAPABILITY_CONFIGURE,
                    CAPABILITY_PROVISIONING,
                    CAPABILITY_IMAGES,
                    CAPABILITY_CLOUD_INIT,
                ],
                "host": {
                    **HOST,
                    "logical_cpus": 8,
                    "memory_total_bytes": 16 * (1 << 30),
                    "memory_available_bytes": 12 * (1 << 30),
                    "kvm_present": True,
                    "kvm_accessible": True,
                },
                "hypervisor": {
                    "driver": "QEMU",
                    "libvirt_version": 10010000,
                    "hypervisor_version": 9001000,
                    "kvm_supported": True,
                    "vms": [],
                    "storage_pools": [
                        {
                            "uuid": str(POOL_UUID),
                            "name": "nvme",
                            "type": "dir",
                            "state": "running",
                            "capacity_bytes": 200 * (1 << 30),
                            "allocation_bytes": 0,
                            "available_bytes": 200 * (1 << 30),
                            "target_path": "/pool",
                        }
                    ],
                    "networks": [
                        {
                            "uuid": str(NET_UUID),
                            "name": "default",
                            "active": True,
                            "bridge": "virbr0",
                            "forward_mode": "nat",
                        }
                    ],
                },
            }
        )
        await world.local.services.nodes.record_observation(world.node_id, obs)
        pools = (await world.local.browser.get("/api/v1/storage/pools")).json()["items"]
        nets = (await world.local.browser.get("/api/v1/networks")).json()["items"]

        # Reject ambiguous provision passing both customization_spec_id and explicit cloud_init
        conflict = await world.local.post(
            f"{BASE}/provision",
            {
                "name": "ConflictVm",
                "vcpus": 1,
                "memory_mib": 512,
                "disk_gib": 10,
                "image_version_id": published_image_id,
                "customization_spec_id": spec_id,
                "cloud_init": {"hostname": "c1", "username": "ops", "ssh_authorized_keys": [SSH_KEY]},
                "storage_pool_id": pools[0]["id"],
                "network_id": nets[0]["id"],
            },
            key(),
        )
        assert conflict.status_code == 422

        prov = await world.local.post(
            f"{BASE}/provision",
            {
                "name": "BillingNode1",
                "vcpus": 2,
                "memory_mib": 1024,
                "disk_gib": 20,
                "image_version_id": published_image_id,
                "customization_spec_id": spec_id,
                "storage_pool_id": pools[0]["id"],
                "network_id": nets[0]["id"],
            },
            key(),
        )
        assert prov.status_code == 202, prov.text
        task_id = UUID(prov.json()["task_id"])

        async with world.local.services.database.transaction() as session:
            task = (await session.execute(select(OperationTask).where(OperationTask.id == task_id))).scalar_one()
            queued_ci = task.command["provision"]["cloud_init"]
            assert queued_ci["hostname"] == "app-billingnode1"
            assert queued_ci["dns_domain"] == "corp.internal"
            assert queued_ci["packages"] == ["qemu-guest-agent"]
            assert queued_ci["network"]["addresses"] == ["10.20.0.15/24"]
    finally:
        world.local.app.dependency_overrides.pop(get_library_service, None)
