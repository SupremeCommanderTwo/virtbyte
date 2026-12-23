"""
End-to-end Slice 11 (hardware catalogue & template defaults) and Slice 12 (retained disks,
fences, reattachment, detachment and retention receipts) route + engine + agent tests.
"""

import hashlib
from pathlib import Path
from uuid import UUID

from harness import LocalBackend
from provision_support import BASE, GIB, PROJECT, Cloud, build_cloud, key, request_body
from sqlalchemy import select

from virtbyte_backend.models import ImageVersion, NetworkPort, RetentionReceipt


async def _seed_ready_image(imaged: LocalBackend, tmp_path: Path) -> UUID:
    payload = b"QCOW2-TEST-IMAGE"
    digest = hashlib.sha256(payload).hexdigest()
    artifact = "ready/test-image.qcow2"
    target = tmp_path / "images" / artifact
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)

    image = ImageVersion(
        project_id=UUID(PROJECT),
        name="ubuntu-test",
        source_sha256=digest,
        source_bytes=len(payload),
        state="READY",
        artifact_path=artifact,
        sha256=digest,
        file_bytes=len(payload),
        virtual_bytes=4 * GIB,
        source_format="qcow2",
    )
    async with imaged.services.database.transaction() as session:
        session.add(image)
        await session.flush()
        return image.id


async def _run_and_report(cloud: Cloud) -> None:
    await cloud.run()
    for site in cloud.sites:
        await site.report()


async def test_template_hardware_inheritance_override_and_multinic_configure(
    imaged: LocalBackend, tmp_path: Path
) -> None:
    cloud = await build_cloud(imaged, tmp_path / "cloud", sites=1, cpus=8, memory=16 * GIB)
    try:
        site = cloud.sites[0]
        image_id = await _seed_ready_image(imaged, tmp_path)

        bad_tpl = await imaged.post(
            f"{BASE}/templates",
            {
                "name": "bad-topology",
                "image_version_id": str(image_id),
                "vcpus": 4,
                "memory_mib": 2048,
                "disk_gib": 10,
                "hardware": {"cpu_sockets": 2, "cpu_cores": 1, "cpu_threads": 1},
            },
            key(),
        )
        assert bad_tpl.status_code == 422

        tpl_hw = {
            "firmware": "efi",
            "cpu_mode": "host-passthrough",
            "cpu_sockets": 1,
            "cpu_cores": 2,
            "cpu_threads": 2,
            "sound": "ich9",
            "tpm": "emulator-2.0",
            "watchdog": "i6300esb",
            "watchdog_action": "poweroff",
            "panic": "isa",
            "extra_nics": [{"model": "e1000e", "link_state": "down"}],
        }
        tpl_resp = await imaged.post(
            f"{BASE}/templates",
            {
                "name": "efi-template",
                "image_version_id": str(image_id),
                "vcpus": 4,
                "memory_mib": 2048,
                "disk_gib": 10,
                "hardware": tpl_hw,
            },
            key(),
        )
        assert tpl_resp.status_code == 201
        tpl = tpl_resp.json()
        assert tpl["hardware"]["firmware"] == "efi"
        assert tpl["hardware"]["tpm"] == "emulator-2.0"

        prov_inherited = await imaged.post(
            f"{BASE}/provision",
            {
                "name": "vm-inherited",
                "template_id": tpl["id"],
                "storage_pool_id": str(site.pool_id),
                "network_id": str(site.network_id),
            },
            key(),
        )
        assert prov_inherited.status_code == 202
        vm1_id = prov_inherited.json()["vm_id"]
        await _run_and_report(cloud)

        vm1_view = (await imaged.browser.get(f"{BASE}/vms/{vm1_id}")).json()
        assert vm1_view["hardware"]["firmware"] == "efi"
        assert vm1_view["hardware"]["tpm"] == "emulator-2.0"

        domain = await site.hypervisor.lookup_domain(UUID(vm1_view["libvirt_uuid"]))
        assert domain.cpu is not None and domain.cpu.topology is not None and domain.cpu.topology.cores == 2
        assert domain.devices is not None
        assert len(domain.devices.interfaces) == 2
        assert len(domain.devices.tpms) == 1 and domain.devices.tpms[0].model == "tpm-crb"
        assert len(domain.devices.watchdogs) == 1
        assert len(domain.devices.panics) == 1

        async with imaged.services.database.transaction() as session:
            ports = list(
                (
                    await session.scalars(
                        select(NetworkPort).where(NetworkPort.vm_id == UUID(vm1_id)).order_by(NetworkPort.slot)
                    )
                ).all()
            )
            assert [p.slot for p in ports] == [0, 1]
            extra_mac = ports[1].mac

        cfg_resp = await imaged.post(
            f"{BASE}/vms/{vm1_id}/configure",
            {
                "expected_generation": vm1_view["generation"],
                "vcpus": 2,
                "memory_mib": 1024,
                "hardware": {
                    "firmware": "efi",
                    "cpu_mode": "custom",
                    "cpu_model_name": "Skylake-Server",
                    "numa_nodes": 2,
                    "memory_backing": "memfd",
                    "extra_nics": [{"model": "virtio", "queues": 2}],
                },
            },
            key(),
        )
        assert cfg_resp.status_code == 202
        await _run_and_report(cloud)

        vm1_after = (await imaged.browser.get(f"{BASE}/vms/{vm1_id}")).json()
        assert vm1_after["hardware"]["cpu_model_name"] == "Skylake-Server"
        async with imaged.services.database.transaction() as session:
            ports_after = list(
                (
                    await session.scalars(
                        select(NetworkPort).where(NetworkPort.vm_id == UUID(vm1_id)).order_by(NetworkPort.slot)
                    )
                ).all()
            )
            assert len(ports_after) == 2 and ports_after[1].mac == extra_mac

        # Shrinking extra_nics trims backend ports cleanly.
        shrink_resp = await imaged.post(
            f"{BASE}/vms/{vm1_id}/configure",
            {
                "expected_generation": vm1_after["generation"],
                "vcpus": 2,
                "memory_mib": 1024,
                "hardware": {"firmware": "efi"},
            },
            key(),
        )
        assert shrink_resp.status_code == 202
        await _run_and_report(cloud)

        async with imaged.services.database.transaction() as session:
            ports_shrunk = list(
                (await session.scalars(select(NetworkPort).where(NetworkPort.vm_id == UUID(vm1_id)))).all()
            )
            assert [p.slot for p in ports_shrunk] == [0]
    finally:
        cloud.close()


async def test_retained_disk_reuse_fence_receipts_detach_and_delete_owned_safety(
    local: LocalBackend, tmp_path: Path
) -> None:
    cloud = await build_cloud(local, tmp_path, sites=1, pool_free=25 * GIB)
    try:
        site = cloud.sites[0]

        src_prov = await local.post(
            f"{BASE}/provision",
            request_body(site, name="src-vm", image_version_id=None, disk_gib=10, data_disks=[{"size_gib": 5}]),
            key(),
        )
        assert src_prov.status_code == 202
        src_vm_id = src_prov.json()["vm_id"]
        await _run_and_report(cloud)

        src_view = (await local.browser.get(f"{BASE}/vms/{src_vm_id}")).json()
        del_src = await local.post(
            f"{BASE}/vms/{src_vm_id}/delete",
            {"expected_generation": src_view["generation"], "confirmation_name": "src-vm", "disks": "retain"},
            key(),
        )
        assert del_src.status_code == 202
        await _run_and_report(cloud)

        async with local.services.database.transaction() as session:
            receipts = list(
                (await session.scalars(select(RetentionReceipt).where(RetentionReceipt.vm_id == UUID(src_vm_id)))).all()
            )
            assert len(receipts) == 2

        attachable = (await local.browser.get(f"{BASE}/attachable-disks")).json()["items"]
        src_data_disk = next(d for d in attachable if d["role"] == "data" and d["origin_vm_id"] == src_vm_id)
        assert src_data_disk["retention_verified"] is True
        assert src_data_disk["cleanup_retired"] is False
        assert src_data_disk["attachment_epoch"] == 1

        # Pool has 25 GiB - 15 GiB retained = 10 GiB free; attaching 5 GiB retained adds zero extra bytes!
        dst_prov = await local.post(
            f"{BASE}/provision",
            request_body(
                site,
                name="consumer-vm",
                image_version_id=None,
                disk_gib=8,
                attached_disk_ids=[src_data_disk["id"]],
            ),
            key(),
        )
        assert dst_prov.status_code == 202
        dst_vm_id = dst_prov.json()["vm_id"]
        await _run_and_report(cloud)

        disk_detail = (await local.browser.get(f"{BASE}/disks/{src_data_disk['id']}")).json()
        assert disk_detail["attached_vm_id"] == dst_vm_id
        assert disk_detail["attachment_state"] == "ATTACHED"
        assert disk_detail["attachment_epoch"] == 2
        assert disk_detail["cleanup_retired"] is True

        attachable_after = (await local.browser.get(f"{BASE}/attachable-disks")).json()["items"]
        assert all(d["id"] != src_data_disk["id"] for d in attachable_after)

        # Source VM cleanup is now permanently fenced -> 409 Conflict.
        src_tombstone = (await local.browser.get(f"{BASE}/vms/{src_vm_id}")).json()
        fenced_cleanup = await local.post(
            f"{BASE}/vms/{src_vm_id}/retained-disks/cleanup",
            {"expected_generation": src_tombstone["generation"], "confirmation_name": "src-vm"},
            key(),
        )
        assert fenced_cleanup.status_code == 409

        # Deleting consumer VM with delete_owned must remove consumer volumes yet preserve & detach src_data_disk.
        dst_view = (await local.browser.get(f"{BASE}/vms/{dst_vm_id}")).json()
        del_dst = await local.post(
            f"{BASE}/vms/{dst_vm_id}/delete",
            {
                "expected_generation": dst_view["generation"],
                "confirmation_name": "consumer-vm",
                "disks": "delete_owned",
            },
            key(),
        )
        assert del_dst.status_code == 202
        await _run_and_report(cloud)

        volumes = set(await site.volumes_left())
        assert src_data_disk["volume_name"] in volumes
        assert f"virtbyte-{dst_vm_id}-root.qcow2" not in volumes

        disk_reclaimed = (await local.browser.get(f"{BASE}/disks/{src_data_disk['id']}")).json()
        assert disk_reclaimed["state"] == "RETAINED"
        assert disk_reclaimed["attached_vm_id"] is None

        # Attach via configure onto another stopped VM and verify epoch bumps to 3, then detach to [].
        other_prov = await local.post(
            f"{BASE}/provision",
            request_body(site, name="second-holder", image_version_id=None, disk_gib=4),
            key(),
        )
        assert other_prov.status_code == 202
        other_vm_id = other_prov.json()["vm_id"]
        await _run_and_report(cloud)

        other_view = (await local.browser.get(f"{BASE}/vms/{other_vm_id}")).json()
        cfg_attach = await local.post(
            f"{BASE}/vms/{other_vm_id}/configure",
            {
                "expected_generation": other_view["generation"],
                "vcpus": 2,
                "memory_mib": 1024,
                "hardware": other_view["hardware"],
                "attached_disk_ids": [src_data_disk["id"]],
            },
            key(),
        )
        assert cfg_attach.status_code == 202
        await _run_and_report(cloud)

        attached_again = (await local.browser.get(f"{BASE}/disks/{src_data_disk['id']}")).json()
        assert attached_again["attached_vm_id"] == other_vm_id
        assert attached_again["attachment_epoch"] == 3

        other_view_2 = (await local.browser.get(f"{BASE}/vms/{other_vm_id}")).json()
        cfg_detach = await local.post(
            f"{BASE}/vms/{other_vm_id}/configure",
            {
                "expected_generation": other_view_2["generation"],
                "vcpus": 2,
                "memory_mib": 1024,
                "hardware": other_view_2["hardware"],
                "attached_disk_ids": [],
            },
            key(),
        )
        assert cfg_detach.status_code == 202
        await _run_and_report(cloud)

        final_disk = (await local.browser.get(f"{BASE}/disks/{src_data_disk['id']}")).json()
        assert final_disk["attached_vm_id"] is None
    finally:
        cloud.close()
