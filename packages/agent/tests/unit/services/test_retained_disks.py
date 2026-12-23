"""
Agent journal and lifecycle enforcement for retained disk attachment, cleanup fences and delete safety.
"""

from pathlib import Path
from uuid import uuid4

from packages.agent.tests.unit.services.test_lifecycle import Site
from virtbyte_contracts.commands import (
    AttachedDiskSpec,
    CleanupSpec,
    CommandKind,
    CommandOutcome,
    ConfigureSpec,
    DataDiskSpec,
    DeletePolicy,
    DeleteSpec,
    HardwareProfile,
    ProvisionSpec,
)


async def test_attached_retained_disk_fences_cleanup_and_survives_consumer_delete_owned(tmp_path: Path) -> None:
    site = Site(tmp_path)
    await site.start()
    try:
        src_vm, src_guest = await site.provisioned()
        src_data_vol = f"virtbyte-{src_vm}-data1.qcow2"
        retained_resp = await site.run(
            site.command(
                CommandKind.DELETE,
                src_vm,
                src_guest,
                delete=DeleteSpec(
                    policy=DeletePolicy.RETAIN, storage_pool_uuid=site.pool, data_disk_count=1, has_seed=False
                ),
            )
        )
        assert retained_resp.outcome is CommandOutcome.SUCCEEDED

        disk_id = uuid4()
        attachment = AttachedDiskSpec(
            disk_id=disk_id,
            source_vm_id=src_vm,
            pool_uuid=site.pool,
            volume_name=src_data_vol,
            slot=1,
            attachment_epoch=2,
            capacity_bytes=1 << 30,
        )
        dst_vm, dst_guest = uuid4(), uuid4()
        prov_resp = await site.run(
            site.command(
                CommandKind.PROVISION,
                dst_vm,
                dst_guest,
                provision=ProvisionSpec(
                    name="consumer",
                    vcpus=2,
                    memory_mib=2048,
                    disk_gib=10,
                    storage_pool_uuid=site.pool,
                    network_uuid=site.network,
                    mac="52:54:00:aa:bb:cc",
                    data_disks=[DataDiskSpec(size_gib=5)],
                    attached_disks=[attachment],
                ),
            )
        )
        assert prov_resp.outcome is CommandOutcome.SUCCEEDED

        fenced_cleanup = await site.run(
            site.command(
                CommandKind.CLEANUP,
                src_vm,
                src_guest,
                cleanup=CleanupSpec(storage_pool_uuid=site.pool, data_disk_count=1, has_seed=False),
            )
        )
        assert fenced_cleanup.outcome is CommandOutcome.FAILED

        stale_epoch = AttachedDiskSpec(**(attachment.model_dump() | {"attachment_epoch": 2}))
        stolen_resp = await site.run(
            site.command(
                CommandKind.PROVISION,
                uuid4(),
                uuid4(),
                provision=ProvisionSpec(
                    name="thief",
                    vcpus=1,
                    memory_mib=512,
                    disk_gib=5,
                    storage_pool_uuid=site.pool,
                    network_uuid=site.network,
                    mac="52:54:00:aa:bb:cd",
                    attached_disks=[stale_epoch],
                ),
            )
        )
        assert stolen_resp.outcome is CommandOutcome.FAILED
        assert stolen_resp.stage == "fenced"

        del_consumer = await site.run(
            site.command(
                CommandKind.DELETE,
                dst_vm,
                dst_guest,
                delete=DeleteSpec(
                    policy=DeletePolicy.DELETE_OWNED,
                    storage_pool_uuid=site.pool,
                    data_disk_count=1,
                    has_seed=False,
                    attached_disks=[attachment],
                ),
            )
        )
        assert del_consumer.outcome is CommandOutcome.SUCCEEDED

        volumes = {v.name for v in await site.host.list_pool_volumes(site.pool)}
        assert src_data_vol in volumes
        assert f"virtbyte-{dst_vm}-root.qcow2" not in volumes

        next_attachment = AttachedDiskSpec(**(attachment.model_dump() | {"attachment_epoch": 3}))
        holder_vm, holder_guest = await site.provisioned()
        re_resp = await site.run(
            site.command(
                CommandKind.CONFIGURE,
                holder_vm,
                holder_guest,
                configure=ConfigureSpec(
                    vcpus=2,
                    memory_mib=2048,
                    hardware=HardwareProfile(),
                    storage_pool_uuid=site.pool,
                    data_disk_count=1,
                    has_seed=False,
                    attached_disks=[next_attachment],
                ),
            )
        )
        assert re_resp.outcome is CommandOutcome.SUCCEEDED
    finally:
        site.journal.close()
