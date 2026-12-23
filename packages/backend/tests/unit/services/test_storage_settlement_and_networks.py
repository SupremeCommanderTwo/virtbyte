"""
Unit tests for storage pools/OVA/disk control, settlement rules, and network IPAM coordinator.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.errors import (
    DiskNotFoundError,
    InvalidRequestError,
    IpAllocationNotFoundError,
    NetworkingConflictError,
    NodeNotFoundError,
    NodeUnavailableError,
    OvaExportNotFoundError,
    OvaImportError,
    ProjectNotFoundError,
    StoragePolicyExistsError,
    StoragePolicyNotFoundError,
    VirtualNetworkNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import (
    BackupSchedule,
    Cluster,
    FaultTolerancePair,
    MigrationOperation,
    Network,
    Node,
    OperationTask,
    OvaExport,
    Project,
    StoragePool,
    VirtualDisk,
    VmBackup,
    VmSnapshot,
)
from virtbyte_backend.models.compute import ManagedVm
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.schemas.networking import ProjectIpAllocationRequest, VirtualNetworkCreate
from virtbyte_backend.schemas.storage_clusters import (
    DiskQosUpdateRequest,
    DiskReclaimRequest,
    StorageSourceDiscoverRequest,
)
from virtbyte_backend.schemas.storage_ops import (
    CloneVolumeRequest,
    CreateStoragePolicyRequest,
    CreateStoragePoolRequest,
    CreateVolumeRequest,
    PullPoolVolumeRequest,
    ResizeVolumeRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.networking.networks_ipam import NetworkIpamCoordinator
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.settlement.context import SettlementOutcome, SettlementRepos
from virtbyte_backend.services.settlement.resilience_rules import (
    ft_configured,
    hot_plugged_cpu_mem,
    hot_plugged_device,
    live_migrated,
)
from virtbyte_backend.services.settlement.storage_rules import (
    backup_created,
    backup_deleted,
    backup_restored,
    disk_moved,
    disk_resized,
    ova_exported,
    reverted,
    snapshot_created,
    snapshot_deleted,
)
from virtbyte_backend.services.storage_ops.disk_control import DiskControlService
from virtbyte_backend.services.storage_ops.ova import OvaCoordinator
from virtbyte_backend.services.storage_ops.pools import PoolOpsCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN, CAPABILITY_STORAGE_ADMIN, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.commands import (
    CommandOutcome,
    CommandResponse,
    ExtraNicSpec,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
)
from virtbyte_contracts.networking import HostNetworkResult
from virtbyte_contracts.storage import (
    DiskIoTuneResult,
    DiskReclaimResult,
    HostPoolResult,
    StorageSourceEntry,
    VolumeEntry,
    VolumeUploadResult,
)


def _make_ova_bytes(tmp_path: Path) -> tuple[bytes, int]:
    work = tmp_path / "ova-src"
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk0.raw"
    disk.write_bytes(b"RAW-DISK-CONTENT" * 16)
    ovf = work / "appliance.ovf"
    ovf.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1"
          xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1"
          xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData">
  <References><File ovf:id="file1" ovf:href="disk0.raw"/></References>
  <DiskSection>
    <Disk ovf:diskId="vmdisk1" ovf:fileRef="file1" ovf:capacity="1" ovf:capacityAllocationUnits="byte * 2^30"/>
  </DiskSection>
  <VirtualSystem ovf:id="ova-test">
    <Name>ova-test</Name>
    <VirtualHardwareSection>
      <Item><rasd:ResourceType>3</rasd:ResourceType><rasd:VirtualQuantity>2</rasd:VirtualQuantity></Item>
      <Item><rasd:ResourceType>4</rasd:ResourceType><rasd:VirtualQuantity>512</rasd:VirtualQuantity></Item>
      <Item><rasd:ResourceType>17</rasd:ResourceType><rasd:HostResource>ovf:/disk/vmdisk1</rasd:HostResource></Item>
    </VirtualHardwareSection>
  </VirtualSystem>
</Envelope>""",
        encoding="utf-8",
    )
    ova_file = tmp_path / "sample.ova"
    with tarfile.open(ova_file, "w") as tf:
        tf.add(ovf, arcname="appliance.ovf")
        tf.add(disk, arcname="disk0.raw")
    raw = ova_file.read_bytes()
    return raw, len(raw)


async def test_storage_pools_ova_and_disk_control_paths(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool_id, pool2_id, net_id, disk_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool_uuid = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-st"))
            session.add(Project(id=project_id, name="p-st"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-st",
                    endpoint="https://10.0.0.31:8443",
                    certificate_sha256=b"s" * 32,
                    capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_STORAGE_ADMIN],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add_all(
                [
                    StoragePool(
                        id=pool_id,
                        node_id=node_id,
                        pool_uuid=pool_uuid,
                        name="st-pool",
                        type="dir",
                        state="active",
                        capacity_bytes=100 << 30,
                        allocation_bytes=20 << 30,
                        available_bytes=80 << 30,
                        first_seen_at=now,
                    ),
                    StoragePool(
                        id=pool2_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="st-pool2",
                        type="dir",
                        state="active",
                        capacity_bytes=100 << 30,
                        allocation_bytes=10 << 30,
                        available_bytes=90 << 30,
                        first_seen_at=now,
                    ),
                ]
            )
            session.add(
                Network(id=net_id, node_id=node_id, network_uuid=uuid4(), name="n-st", active=True, first_seen_at=now)
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-st",
                    vcpus=2,
                    memory_bytes=1 << 30,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add(
                VirtualDisk(
                    id=disk_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool_id,
                    volume_name="disk0.qcow2",
                    role="root",
                    slot=0,
                    capacity_bytes=10 << 30,
                    state="READY",
                )
            )

        vol_ok = VolumeEntry(name="vol1.qcow2", capacity_bytes=10 << 30, allocation_bytes=1 << 30, format="qcow2")
        pull_ok = VolumeUploadResult(
            volume=vol_ok, sha256="a" * 64, file_bytes=100, virtual_bytes=200, source_format="qcow2"
        )
        host_pool = HostPoolResult(
            uuid=pool_uuid,
            name="new-pool",
            pool_type="dir",
            target_path="/var/lib/vb/pool",
            state="running",
            capacity_bytes=100 << 30,
            allocation_bytes=0,
            available_bytes=100 << 30,
        )

        async def _empty_stream() -> AsyncIterator[bytes]:
            yield b"chunk"

        ova_raw, ova_len = _make_ova_bytes(tmp_path)
        agents = SimpleNamespace(
            define_storage_pool=AsyncMock(return_value=host_pool),
            refresh_storage_pool=AsyncMock(return_value=host_pool),
            delete_storage_pool=AsyncMock(),
            list_pool_volumes=AsyncMock(return_value=[vol_ok]),
            create_pool_volume=AsyncMock(return_value=vol_ok),
            delete_pool_volume=AsyncMock(),
            open_pool_volume_stream=AsyncMock(return_value=_empty_stream()),
            clone_pool_volume=AsyncMock(return_value=vol_ok),
            resize_pool_volume=AsyncMock(return_value=vol_ok),
            pull_pool_volume_from_url=AsyncMock(return_value=pull_ok),
            read_ova_export=AsyncMock(return_value=b"OVA-BYTES"),
            delete_ova_export=AsyncMock(),
            apply_disk_io_tune=AsyncMock(
                return_value=DiskIoTuneResult(
                    device_target="vda",
                    read_iops_sec=0,
                    write_iops_sec=0,
                    read_bytes_sec=0,
                    write_bytes_sec=0,
                    applied_live=False,
                )
            ),
            reclaim_disk_filesystems=AsyncMock(
                return_value=DiskReclaimResult(libvirt_uuid=uuid4(), mount_point="/", trimmed=True, detail="ok")
            ),
            discover_storage_sources=AsyncMock(
                return_value=[StorageSourceEntry(pool_type="netfs", source_path="/srv/nfs", summary="/srv/nfs export")]
            ),
        )
        store = ImageStore(tmp_path / "imgstore")

        # PoolOpsCoordinator happy + AgentError error branches + policy CRUD
        async with db.transaction() as session:
            from virtbyte_backend.repositories.nodes import NodeRepository

            ops = StorageOpsRepository(session)
            support = StorageSupport(NodeRepository(session), agents, store)
            pools_coord = PoolOpsCoordinator(ops, support, clock=clock)

            created_pool = await pools_coord.create_pool(
                CreateStoragePoolRequest(
                    node_id=node_id, name="new-pool", pool_type="dir", target_path="/var/lib/vb/pool"
                )
            )
            assert len(await pools_coord.list_managed_pools(node_id)) == 1
            assert (await pools_coord.refresh_pool(node_id, created_pool.libvirt_uuid or pool_uuid)).name == "new-pool"
            assert len(await pools_coord.list_volumes(node_id, pool_uuid)) == 1
            assert (
                await pools_coord.create_volume(
                    node_id, pool_uuid, CreateVolumeRequest(name="v1.qcow2", capacity_gib=2)
                )
            ).name == "vol1.qcow2"
            assert (
                await pools_coord.clone_volume(
                    node_id, pool_uuid, CloneVolumeRequest(target_volume_name="v2.qcow2", source_volume_name="v1.qcow2")
                )
            ).name == "vol1.qcow2"
            assert (
                await pools_coord.resize_volume(node_id, pool_uuid, "v1.qcow2", ResizeVolumeRequest(capacity_gib=5))
            ).name == "vol1.qcow2"
            assert (
                await pools_coord.pull_volume_from_url(
                    node_id,
                    pool_uuid,
                    PullPoolVolumeRequest(
                        source_url="https://example.com/a.img", volume_name="a.img", media_kind="image"
                    ),
                )
            ).file_bytes == 100
            assert [c async for c in await pools_coord.download_volume(node_id, pool_uuid, "v1.qcow2")] == [b"chunk"]
            assert await pools_coord.has_active_pool() is True

            # Policy CRUD + duplicates/missing
            pol = await pools_coord.create_policy(
                CreateStoragePolicyRequest(name="gold", pool_types=["dir"], read_iops_sec=500, write_iops_sec=250)
            )
            assert len(await pools_coord.list_policies()) == 1
            with pytest.raises(StoragePolicyExistsError):
                await pools_coord.create_policy(CreateStoragePolicyRequest(name="gold", pool_types=["dir"]))

            # AgentError propagation across PoolOps methods
            agents.refresh_storage_pool = AsyncMock(side_effect=AgentError("r err"))
            agents.list_pool_volumes = AsyncMock(side_effect=AgentError("l err"))
            agents.create_pool_volume = AsyncMock(side_effect=AgentError("c err"))
            agents.open_pool_volume_stream = AsyncMock(side_effect=AgentError("o err"))
            agents.clone_pool_volume = AsyncMock(side_effect=AgentError("cl err"))
            agents.resize_pool_volume = AsyncMock(side_effect=AgentError("rz err"))
            agents.pull_pool_volume_from_url = AsyncMock(side_effect=AgentError("pu err"))
            agents.delete_storage_pool = AsyncMock(side_effect=AgentError("dp err"))
            for coro in [
                pools_coord.refresh_pool(node_id, pool_uuid),
                pools_coord.list_volumes(node_id, pool_uuid),
                pools_coord.create_volume(node_id, pool_uuid, CreateVolumeRequest(name="x.qcow2", capacity_gib=1)),
                pools_coord.download_volume(node_id, pool_uuid, "x.qcow2"),
                pools_coord.clone_volume(
                    node_id, pool_uuid, CloneVolumeRequest(target_volume_name="b.qcow2", source_volume_name="a.qcow2")
                ),
                pools_coord.resize_volume(node_id, pool_uuid, "x.qcow2", ResizeVolumeRequest(capacity_gib=3)),
                pools_coord.pull_volume_from_url(
                    node_id,
                    pool_uuid,
                    PullPoolVolumeRequest(source_url="https://example.com/x.img", volume_name="x.img"),
                ),
                pools_coord.delete_pool(node_id, created_pool.libvirt_uuid or pool_uuid),
            ]:
                with pytest.raises(NodeUnavailableError):
                    await coro
            agents.delete_storage_pool = AsyncMock()
            await pools_coord.delete_pool(node_id, created_pool.libvirt_uuid or pool_uuid)

            # DiskControlService QoS update + policy binding + reclaim + discover
            dctl = DiskControlService(session, agents)
            with pytest.raises(VmNotFoundError):
                await dctl.update_disk_qos(project_id, uuid4(), disk_id, DiskQosUpdateRequest(read_iops_sec=100))
            with pytest.raises(DiskNotFoundError):
                await dctl.update_disk_qos(project_id, vm_id, uuid4(), DiskQosUpdateRequest(read_iops_sec=100))
            with pytest.raises(StoragePolicyNotFoundError):
                await dctl.update_disk_qos(project_id, vm_id, disk_id, DiskQosUpdateRequest(storage_policy_id=uuid4()))

            dview = await dctl.update_disk_qos(
                project_id,
                vm_id,
                disk_id,
                DiskQosUpdateRequest(
                    storage_policy_id=pol.id, read_bytes_sec=1000, write_bytes_sec=500, thin_provisioned=True
                ),
            )
            assert dview.read_iops_sec == 500
            cleared = await dctl.update_disk_qos(
                project_id, vm_id, disk_id, DiskQosUpdateRequest(storage_policy_id=None)
            )
            assert cleared.storage_policy_id is None
            with pytest.raises(StoragePolicyNotFoundError):
                await pools_coord.delete_policy(uuid4())
            await pools_coord.delete_policy(pol.id)

            assert (
                await dctl.reclaim_disk(project_id, vm_id, disk_id, DiskReclaimRequest(mount_point="/"))
            ).trimmed is True
            with pytest.raises(VmNotFoundError):
                await dctl.reclaim_disk(project_id, uuid4(), disk_id, DiskReclaimRequest())
            with pytest.raises(DiskNotFoundError):
                await dctl.reclaim_disk(project_id, vm_id, uuid4(), DiskReclaimRequest())
            with pytest.raises(NodeUnavailableError):
                await DiskControlService(session, None).reclaim_disk(project_id, vm_id, disk_id, DiskReclaimRequest())
            assert (
                len(await dctl.discover_sources(StorageSourceDiscoverRequest(node_id=node_id, pool_type="netfs"))) == 1
            )
            with pytest.raises(NodeNotFoundError):
                await dctl.discover_sources(StorageSourceDiscoverRequest(node_id=uuid4(), pool_type="netfs"))
            with pytest.raises(NodeUnavailableError):
                await DiskControlService(session, None).discover_sources(
                    StorageSourceDiscoverRequest(node_id=node_id, pool_type="netfs")
                )

            # OvaCoordinator export stream/fallback + delete + import_ova via legacy store + error handling
            adm = Admission(session, policy, clock)
            comp = ComputeService(session, adm, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            mgmt = ManagementService(session, adm, comp, prov, clock)
            ova = OvaCoordinator(session, adm, mgmt, support)

            exp_id = uuid4()
            session.add(
                OvaExport(
                    id=exp_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    node_id=node_id,
                    name="exp1",
                    filename="exp1.ova",
                    state="READY",
                )
            )
            await session.flush()
            fname, stream = await ova.stream_ova_export(project_id, vm_id, exp_id)
            assert fname == "exp1.ova" and [c async for c in stream] == [b"OVA-BYTES"]

            with pytest.raises(OvaExportNotFoundError):
                await ova.stream_ova_export(project_id, vm_id, uuid4())

            bad_tar_buf = io.BytesIO()
            with tarfile.open(fileobj=bad_tar_buf, mode="w"):
                pass
            bad_tar_bytes = bad_tar_buf.getvalue()

            async def _bad_ova_chunks() -> AsyncIterator[bytes]:
                yield bad_tar_bytes

            with pytest.raises(ProjectNotFoundError):
                await ova.import_ova(uuid4(), UploadStream(_bad_ova_chunks(), len(bad_tar_bytes)))
            with pytest.raises(OvaImportError):
                await ova.import_ova(project_id, UploadStream(_bad_ova_chunks(), len(bad_tar_bytes)))

            async def _good_ova_chunks() -> AsyncIterator[bytes]:
                yield ova_raw

            imported = await ova.import_ova(project_id, UploadStream(_good_ova_chunks(), ova_len))
            assert imported.name == "ova-test-template"

            await ova.delete_ova_export(project_id, vm_id, exp_id)
            with pytest.raises(OvaExportNotFoundError):
                await ova.delete_ova_export(project_id, vm_id, exp_id)
    finally:
        await db.dispose()


async def test_settlement_rules_and_networks_ipam_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, node2_id, project_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool1_id, pool2_id, vm_id, disk_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool2_uuid = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-set"))
            session.add(Project(id=project_id, name="p-set"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=node_id,
                        cluster_id=cluster_id,
                        name="n-set1",
                        endpoint="https://10.0.0.32:8443",
                        certificate_sha256=b"t" * 32,
                        capabilities=[CAPABILITY_NETWORK_ADMIN],
                        last_seen_at=now,
                    ),
                    Node(
                        id=node2_id,
                        cluster_id=cluster_id,
                        name="n-set2",
                        endpoint="https://10.0.0.33:8443",
                        certificate_sha256=b"u" * 32,
                        capabilities=[CAPABILITY_NETWORK_ADMIN],
                        last_seen_at=now,
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    StoragePool(
                        id=pool1_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="sp1",
                        type="dir",
                        state="active",
                        capacity_bytes=50 << 30,
                        allocation_bytes=0,
                        available_bytes=50 << 30,
                        first_seen_at=now,
                    ),
                    StoragePool(
                        id=pool2_id,
                        node_id=node_id,
                        pool_uuid=pool2_uuid,
                        name="sp2",
                        type="dir",
                        state="active",
                        capacity_bytes=50 << 30,
                        allocation_bytes=0,
                        available_bytes=50 << 30,
                        first_seen_at=now,
                    ),
                ]
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-set",
                    vcpus=2,
                    memory_bytes=1 << 30,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add(
                VirtualDisk(
                    id=disk_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool1_id,
                    volume_name=f"virtbyte-{vm_id}-data1.qcow2",
                    role="data",
                    slot=1,
                    capacity_bytes=10 << 30,
                    state="READY",
                )
            )

        # Settlement resilience + storage rules
        async with db.transaction() as session:
            repos = SettlementRepos(session)
            vm = await session.get(ManagedVm, vm_id)
            assert vm is not None

            task_gen = 0

            def _task(cmd: dict[str, object], *, err: str | None = None) -> OperationTask:
                nonlocal task_gen
                task_gen += 1
                t = OperationTask(
                    id=uuid4(),
                    project_id=project_id,
                    vm_id=vm_id,
                    node_id=node_id,
                    kind="configure",
                    generation=task_gen,
                    status="SUCCEEDED",
                    command=cmd,
                    next_attempt_at=now,
                    deadline=now + timedelta(minutes=5),
                    last_error=err,
                )
                session.add(t)
                return t

            # hot_plugged_cpu_mem failure + success
            t_cpu = _task({"hot_plug_cpu_mem": HotPlugCpuMemSpec(vcpus=4, memory_mib=2048).model_dump(mode="json")})
            await session.flush()
            await hot_plugged_cpu_mem(repos, vm, t_cpu, SettlementOutcome(False, now))
            assert vm.vcpus == 2
            await hot_plugged_cpu_mem(repos, vm, t_cpu, SettlementOutcome(True, now))
            assert vm.vcpus == 4 and vm.memory_bytes == 2048 * (1 << 20)

            # hot_plugged_device attach/detach disk & nic + failure
            vol_name = f"virtbyte-{vm_id}-data1.qcow2"
            nic = ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:dd:00:01", model="virtio")
            for spec_obj, ok in [
                (HotPlugDeviceSpec(action="attach_disk", volume_name=vol_name, storage_pool_uuid=pool2_uuid), False),
                (HotPlugDeviceSpec(action="attach_disk", volume_name=vol_name, storage_pool_uuid=pool2_uuid), True),
                (HotPlugDeviceSpec(action="attach_nic", nic=nic), True),
                (HotPlugDeviceSpec(action="detach_nic", nic=nic), True),
                (HotPlugDeviceSpec(action="detach_disk", volume_name=vol_name, storage_pool_uuid=pool2_uuid), True),
            ]:
                t_dev = _task({"hot_plug_device": spec_obj.model_dump(mode="json")})
                await session.flush()
                await hot_plugged_device(repos, vm, t_dev, SettlementOutcome(ok, now))

            # live_migrated + ft_configured
            t_mig = _task(
                {
                    "live_migrate": {
                        "target_node_id": str(node2_id),
                        "target_endpoint": "https://10.0.0.33:8443",
                        "target_uri": "qemu+tls://10.0.0.33/system",
                        "target_pin_sha256_hex": "a" * 64,
                        "dry_run": False,
                    }
                }
            )
            await session.flush()
            mig_op = MigrationOperation(
                project_id=project_id,
                vm_id=vm_id,
                source_node_id=node_id,
                target_node_id=node2_id,
                task_id=t_mig.id,
                state="transferring",
            )
            session.add(mig_op)
            await session.flush()
            await live_migrated(
                repos,
                vm,
                t_mig,
                SettlementOutcome(
                    False,
                    now,
                    CommandResponse(command_id=uuid4(), outcome=CommandOutcome.FAILED, stage="done", message="mig err"),
                ),
            )
            assert mig_op.state == "failed"
            await live_migrated(repos, vm, t_mig, SettlementOutcome(True, now))
            assert vm.node_id == node2_id and mig_op.state == "completed"
            vm.node_id = node_id

            pair = FaultTolerancePair(
                project_id=project_id,
                vm_id=vm_id,
                cluster_id=cluster_id,
                primary_node_id=node_id,
                secondary_node_id=node2_id,
                state="syncing",
            )
            session.add(pair)
            await session.flush()
            for action, ok in [("enable", False), ("enable", True), ("failover", True), ("disable", True)]:
                t_ft = _task(
                    {
                        "ft_configure": {
                            "action": action,
                            "pair_id": str(pair.id),
                            "secondary_node_id": str(node2_id),
                            "secondary_endpoint": "https://10.0.0.33:8443",
                        }
                    }
                )
                await session.flush()
                await ft_configured(repos, vm, t_ft, SettlementOutcome(ok, now))
            assert pair.state == "disabled" and vm.node_id == node2_id
            vm.node_id = node_id

            # Storage settlement rules: snapshots, backups, disk_moved, disk_resized, ova_exported
            snap_p = VmSnapshot(
                project_id=project_id,
                vm_id=vm_id,
                name="s-parent",
                state="READY",
                is_current=True,
                config={"vcpus": 1, "memory_mib": 256, "hardware": {}},
            )
            session.add(snap_p)
            await session.flush()
            snap_c = VmSnapshot(
                project_id=project_id,
                vm_id=vm_id,
                parent_id=snap_p.id,
                name="s-child",
                state="CREATING",
                config={"vcpus": 2, "memory_mib": 512, "hardware": {}},
            )
            session.add(snap_c)
            await session.flush()
            t_sc = _task({"snapshot": {"snapshot_id": str(snap_c.id)}}, err="snap err")
            t_sp = _task({"snapshot": {"snapshot_id": str(snap_p.id)}}, err="revert err")
            await snapshot_created(repos, vm, t_sc, SettlementOutcome(False, now))
            assert snap_c.state == "FAILED"
            await snapshot_created(repos, vm, t_sc, SettlementOutcome(True, now))
            assert snap_c.is_current is True
            await reverted(repos, vm, t_sp, SettlementOutcome(True, now))
            assert vm.vcpus == 1
            await snapshot_deleted(repos, vm, t_sc, SettlementOutcome(False, now))
            await snapshot_deleted(repos, vm, t_sc, SettlementOutcome(True, now))

            sched = BackupSchedule(
                project_id=project_id,
                vm_id=vm_id,
                name="nightly",
                cron_expr="0 2 * * *",
                next_run_at=now + timedelta(days=1),
                retention_count=1,
            )
            session.add(sched)
            await session.flush()
            b1 = VmBackup(
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                schedule_id=sched.id,
                name="b1",
                state="READY",
                created_at=now - timedelta(hours=1),
            )
            b2 = VmBackup(
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                schedule_id=sched.id,
                name="b2",
                state="QUEUED",
                created_at=now,
            )
            session.add_all([b1, b2])
            await session.flush()
            t_b2 = _task({"backup": {"backup_id": str(b2.id)}}, err="bk err")
            await backup_created(repos, t_b2, SettlementOutcome(False, now))
            assert b2.state == "FAILED"
            await backup_created(
                repos,
                t_b2,
                SettlementOutcome(
                    True,
                    now,
                    CommandResponse(
                        command_id=uuid4(),
                        outcome=CommandOutcome.SUCCEEDED,
                        stage="done",
                        backup_bytes=123,
                        backup_checksums={"root": "aa"},
                    ),
                ),
            )
            assert b2.state == "READY"
            await backup_restored(repos, vm, t_b2, SettlementOutcome(True, now))
            await backup_deleted(repos, vm, t_b2, SettlementOutcome(False, now))
            await backup_deleted(repos, vm, t_b2, SettlementOutcome(True, now))

            t_mv = _task(
                {
                    "disk_move": {
                        "disk_id": str(disk_id),
                        "target_pool_uuid": str(pool2_uuid),
                        "volume_name": vol_name,
                        "source_pool_uuid": str(uuid4()),
                        "capacity_bytes": 10 << 30,
                        "configure": {
                            "vcpus": 2,
                            "memory_mib": 1024,
                            "hardware": {},
                            "storage_pool_uuid": str(pool2_uuid),
                            "data_disk_count": 1,
                            "has_seed": False,
                        },
                    }
                }
            )
            await disk_moved(repos, vm, t_mv, SettlementOutcome(True, now))
            t_rz = _task(
                {
                    "disk_resize": {
                        "volume_name": vol_name,
                        "storage_pool_uuid": str(pool2_uuid),
                        "target_dev": "vdb",
                        "new_capacity_bytes": 20 << 30,
                    }
                }
            )
            await disk_resized(repos, vm, t_rz, SettlementOutcome(True, now))
            exp = OvaExport(
                project_id=project_id, vm_id=vm_id, node_id=node_id, name="e2", filename="e2.ova", state="QUEUED"
            )
            session.add(exp)
            await session.flush()
            t_ova = _task({"ova_export": {"export_id": str(exp.id)}}, err="ova err")
            await ova_exported(repos, t_ova, SettlementOutcome(False, now))
            assert exp.state == "FAILED"
            await ova_exported(
                repos,
                t_ova,
                SettlementOutcome(
                    True,
                    now,
                    CommandResponse(
                        command_id=uuid4(),
                        outcome=CommandOutcome.SUCCEEDED,
                        stage="done",
                        ova_bytes=456,
                        ova_sha256="b" * 64,
                    ),
                ),
            )
            assert exp.state == "READY" and exp.size_bytes == 456

        # NetworkIpamCoordinator happy + error branches
        net_agent = SimpleNamespace(
            define_network=AsyncMock(
                return_value=HostNetworkResult(network_uuid=uuid4(), name="net-app", bridge="vbbr0", active=True)
            ),
            delete_network=AsyncMock(),
            sync_floating_ip=AsyncMock(),
        )
        async with db.transaction() as session:
            ipam = NetworkIpamCoordinator(session, Admission(session, policy, clock), net_agent)
            net = await ipam.create_network(
                VirtualNetworkCreate(
                    node_id=node_id,
                    name="net-app",
                    forward_mode="nat",
                    cidr="10.42.0.0/29",
                    gateway_ip="10.42.0.1",
                )
            )
            assert len(await ipam.list_networks(node_id=node_id)) == 1
            with pytest.raises(NetworkingConflictError):
                await ipam.create_network(VirtualNetworkCreate(node_id=node_id, name="net-app"))

            with pytest.raises(VirtualNetworkNotFoundError):
                await ipam.allocate_ip(
                    uuid4(), body=ProjectIpAllocationRequest(virtual_network_id=uuid4()), project_id=project_id
                )
            with pytest.raises(ProjectNotFoundError):
                await ipam.allocate_ip(
                    net.id, body=ProjectIpAllocationRequest(virtual_network_id=net.id), project_id=uuid4()
                )
            fixed_alloc = await ipam.allocate_ip(
                net.id,
                body=ProjectIpAllocationRequest(virtual_network_id=net.id, vm_id=vm_id, mac="52:54:00:11:22:33"),
                project_id=project_id,
            )
            float_alloc = await ipam.allocate_ip(
                net.id,
                body=ProjectIpAllocationRequest(virtual_network_id=net.id, is_floating=True),
                project_id=project_id,
            )
            assert len(await ipam.list_allocations(project_id=project_id)) == 2
            with pytest.raises(InvalidRequestError, match="floating"):
                await ipam.bind_floating_ip(project_id, fixed_alloc.id, vm_id=vm_id)
            with pytest.raises(IpAllocationNotFoundError):
                await ipam.bind_floating_ip(project_id, uuid4(), vm_id=vm_id)

            bound = await ipam.bind_floating_ip(project_id, float_alloc.id, vm_id=vm_id)
            assert bound.bound_vm_id == vm_id
            unbound = await ipam.bind_floating_ip(project_id, float_alloc.id, vm_id=None)
            assert unbound.bound_vm_id is None
            await ipam.bind_floating_ip(project_id, float_alloc.id, vm_id=vm_id)
            await ipam.release_ip(project_id, float_alloc.id)
            with pytest.raises(IpAllocationNotFoundError):
                await ipam.release_ip(project_id, float_alloc.id)

            await ipam.delete_network(net.id)
            with pytest.raises(VirtualNetworkNotFoundError):
                await ipam.delete_network(net.id)
    finally:
        await db.dispose()
