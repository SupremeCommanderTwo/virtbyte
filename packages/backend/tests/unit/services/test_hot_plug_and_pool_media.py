"""
Unit tests for ``HotPlugCoordinator``, ``HotPlugNicCoordinator``, and ``PoolMediaCoordinator``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution, UploadStream
from virtbyte_backend.errors import (
    DiskNotFoundError,
    ImageStateError,
    InvalidRequestError,
    NodeNotFoundError,
    NodeUnavailableError,
    OvaImportError,
    ProjectNotFoundError,
    VmStateError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    Cluster,
    ImageVersion,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    Project,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.images import ImageUrlPullRequest
from virtbyte_backend.schemas.online_ops import (
    HotPlugCpuMemRequest,
    HotPlugDiskAttachRequest,
    HotPlugDiskDetachRequest,
    HotPlugNicAttachRequest,
    HotPlugNicDetachRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.images.pool_media import ImagePoolLimits, PoolMediaCoordinator, safe_image_volume_name
from virtbyte_backend.services.online_ops.hot_plug import HotPlugCoordinator
from virtbyte_backend.services.online_ops.hot_plug_nics import HotPlugNicCoordinator
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_contracts.agent import CAPABILITY_ONLINE_OPS, CAPABILITY_STORAGE_ADMIN, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.storage import AgentOvaImportResult, VolumeEntry, VolumeUploadResult


async def test_hot_plug_cpu_disk_and_nic_coordinators(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4()
    pool_id, net_id, root_disk_id, data_disk_id = uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-hp"))
            session.add(Project(id=project_id, name="p-hp"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-hp",
                    endpoint="https://10.0.0.10:8443",
                    certificate_sha256=b"h" * 32,
                    capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_ONLINE_OPS, CAPABILITY_STORAGE_ADMIN],
                    last_seen_at=now,
                    host_received_at=now,
                    hypervisor_received_at=now,
                    host={
                        "logical_cpus": 16,
                        "memory_total_bytes": 32 << 30,
                        "memory_available_bytes": 16 << 30,
                        "architecture": "x86_64",
                    },
                    hypervisor={"kvm_supported": True},
                )
            )
            await session.flush()
            session.add(
                StoragePool(
                    id=pool_id,
                    node_id=node_id,
                    pool_uuid=uuid4(),
                    name="hp-pool",
                    type="dir",
                    state="active",
                    capacity_bytes=500 << 30,
                    allocation_bytes=20 << 30,
                    available_bytes=480 << 30,
                    first_seen_at=now,
                )
            )
            session.add(
                Network(
                    id=net_id,
                    node_id=node_id,
                    network_uuid=uuid4(),
                    name="hp-net",
                    active=True,
                    first_seen_at=now,
                )
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-hp",
                    vcpus=2,
                    memory_bytes=1 << 30,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add_all(
                [
                    VirtualDisk(
                        id=root_disk_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        pool_id=pool_id,
                        volume_name=f"virtbyte-{vm_id}-root.qcow2",
                        role="root",
                        slot=0,
                        capacity_bytes=10 << 30,
                        state="READY",
                    ),
                    VirtualDisk(
                        id=data_disk_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        pool_id=pool_id,
                        volume_name=f"virtbyte-{vm_id}-data1.qcow2",
                        role="data",
                        slot=1,
                        capacity_bytes=10 << 30,
                        state="READY",
                    ),
                    NetworkPort(
                        project_id=project_id,
                        vm_id=vm_id,
                        network_id=net_id,
                        slot=0,
                        mac="52:54:00:01:02:03",
                    ),
                ]
            )

        async with db.transaction() as session:
            admission = Admission(session, policy, clock)
            prov = ProvisioningService(session, admission, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            vms = ManagedVmRepository(session)
            storage = StorageRepository(session)
            hp = HotPlugCoordinator(admission, prov, vms, storage)
            nic_hp = HotPlugNicCoordinator(admission, prov, storage)

            # hot_plug_cpu_mem refuses stopped VM
            with pytest.raises(VmStateError, match="running VM"):
                await hp.hot_plug_cpu_mem(
                    project_id,
                    vm_id,
                    HotPlugCpuMemRequest(vcpus=4, expected_generation=1),
                    context=OperationContext("op", "r1", "hp-cpu-stopped"),
                )

            # hot_plug_cpu_mem on running VM (stub guest_state -> running)
            admission.guest_state = AsyncMock(return_value="running")  # type: ignore[method-assign]
            res_cpu = await hp.hot_plug_cpu_mem(
                project_id,
                vm_id,
                HotPlugCpuMemRequest(vcpus=4, memory_mib=2048, expected_generation=1),
                context=OperationContext("op", "r2", "hp-cpu-1"),
            )
            assert res_cpu.replayed is False
            replayed_cpu = await hp.hot_plug_cpu_mem(
                project_id,
                vm_id,
                HotPlugCpuMemRequest(vcpus=4, memory_mib=2048, expected_generation=1),
                context=OperationContext("op", "r2", "hp-cpu-1"),
            )
            assert replayed_cpu.replayed is True

        # Finish previous queued task cleanly and advance generation for subsequent hot-plug calls
        async def _finish_task_and_attach_disk() -> None:
            from sqlalchemy import update

            from virtbyte_backend.models import OperationTask

            async with db.transaction() as session:
                await session.execute(
                    update(OperationTask).where(OperationTask.vm_id == vm_id).values(status="SUCCEEDED")
                )

        await _finish_task_and_attach_disk()
        async with db.transaction() as session:
            admission = Admission(session, policy, clock)
            prov = ProvisioningService(session, admission, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            hp = HotPlugCoordinator(admission, prov, ManagedVmRepository(session), StorageRepository(session))
            res_attach = await hp.attach_disk(
                project_id,
                vm_id,
                HotPlugDiskAttachRequest(size_gib=5, expected_generation=2),
                context=OperationContext("op", "r3", "hp-disk-att"),
            )
            assert res_attach.replayed is False

        await _finish_task_and_attach_disk()
        async with db.transaction() as session:
            admission = Admission(session, policy, clock)
            prov = ProvisioningService(session, admission, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            hp = HotPlugCoordinator(admission, prov, ManagedVmRepository(session), StorageRepository(session))
            with pytest.raises(DiskNotFoundError):
                await hp.detach_disk(
                    project_id,
                    vm_id,
                    HotPlugDiskDetachRequest(disk_id=uuid4(), expected_generation=3),
                    context=OperationContext("op", "r4", "hp-disk-miss"),
                )
            res_det = await hp.detach_disk(
                project_id,
                vm_id,
                HotPlugDiskDetachRequest(disk_id=data_disk_id, expected_generation=3),
                context=OperationContext("op", "r5", "hp-disk-det"),
            )
            assert res_det.replayed is False

        await _finish_task_and_attach_disk()
        async with db.transaction() as session:
            admission = Admission(session, policy, clock)
            prov = ProvisioningService(session, admission, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            nic_hp = HotPlugNicCoordinator(admission, prov, StorageRepository(session))
            res_nic = await nic_hp.attach_nic(
                project_id,
                vm_id,
                HotPlugNicAttachRequest(model="virtio", expected_generation=4),
                context=OperationContext("op", "r6", "hp-nic-att"),
            )
            assert res_nic.replayed is False

        await _finish_task_and_attach_disk()
        async with db.transaction() as session:
            admission = Admission(session, policy, clock)
            prov = ProvisioningService(session, admission, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            nic_hp = HotPlugNicCoordinator(admission, prov, StorageRepository(session))
            with pytest.raises(InvalidRequestError, match="no extra NIC"):
                await nic_hp.detach_nic(
                    project_id,
                    vm_id,
                    HotPlugNicDetachRequest(slot=7, expected_generation=5),
                    context=OperationContext("op", "r7", "hp-nic-miss"),
                )
            res_nic_det = await nic_hp.detach_nic(
                project_id,
                vm_id,
                HotPlugNicDetachRequest(slot=1, expected_generation=5),
                context=OperationContext("op", "r8", "hp-nic-det"),
            )
            assert res_nic_det.replayed is False
    finally:
        await db.dispose()


async def test_pool_media_coordinator_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    cluster_id, node_id, project_id, pool_uuid = uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-pm"))
            session.add(Project(id=project_id, name="p-pm"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-pm",
                    endpoint="https://10.0.0.11:8443",
                    certificate_sha256=b"p" * 32,
                    capabilities=[CAPABILITY_STORAGE_ADMIN],
                    last_seen_at=now,
                )
            )

        assert safe_image_volume_name("Ubuntu 24.04!") == "Ubuntu-24.04.qcow2"

        async def _chunks() -> AsyncIterator[bytes]:
            yield b"IMG"

        upload_ok = VolumeUploadResult(
            volume=VolumeEntry(name="ubuntu.qcow2", capacity_bytes=1 << 30, allocation_bytes=3),
            sha256="a" * 64,
            file_bytes=3,
            virtual_bytes=1 << 30,
            source_format="qcow2",
        )
        agents = SimpleNamespace(
            upload_pool_volume_content=AsyncMock(return_value=upload_ok),
            pull_pool_volume_from_url=AsyncMock(return_value=upload_ok),
            delete_pool_volume=AsyncMock(),
            import_ova_to_pool=AsyncMock(
                return_value=AgentOvaImportResult(
                    vm_name="ova-app", vcpus=2, memory_mib=512, disk_filename="d.vmdk", upload=upload_ok
                )
            ),
        )

        async with db.transaction() as session:
            pm = PoolMediaCoordinator(session, agents)
            img = ImageVersion(
                project_id=project_id,
                name="u24",
                source_sha256="a" * 64,
                source_bytes=3,
                state="UPLOADING",
                claim_epoch=1,
                node_id=node_id,
                pool_uuid=pool_uuid,
                volume_name="ubuntu.qcow2",
            )
            session.add(img)
            await session.flush()

            with pytest.raises(InvalidRequestError, match="lease was superseded"):
                await pm.upload_image(img, UploadStream(declared_bytes=3, chunks=_chunks()), expected_epoch=99)

            bad_len = await pm.upload_image(img, UploadStream(declared_bytes=999, chunks=_chunks()))
            assert bad_len.state == "FAILED"

            img.state = "UPLOADING"
            ok_view = await pm.upload_image(img, UploadStream(declared_bytes=3, chunks=_chunks()))
            assert ok_view.state == "READY"

            with pytest.raises(ImageStateError):
                await pm.upload_image(img, UploadStream(declared_bytes=3, chunks=_chunks()))

            pulled = await pm.pull_image(
                project_id,
                ImageUrlPullRequest(
                    name="Jammy", node_id=node_id, pool_uuid=pool_uuid, source_url="https://example.com/u.qcow2"
                ),
                attribution=ResourceAttribution("op", None),
                limits=ImagePoolLimits(max_versions=5, max_reserved_bytes=1 << 30),
            )
            assert pulled.state == "READY"
            await pm.delete_image(img)

            ova = await pm.import_ova(
                project_id,
                PoolDestination(node_id=node_id, pool_uuid=pool_uuid),
                UploadStream(declared_bytes=3, chunks=_chunks()),
            )
            assert ova.vcpus == 2

            # Error branches: missing project, missing node, AgentError -> OvaImportError
            with pytest.raises(ProjectNotFoundError):
                await pm.import_ova(
                    uuid4(),
                    PoolDestination(node_id=node_id, pool_uuid=pool_uuid),
                    UploadStream(declared_bytes=3, chunks=_chunks()),
                )
            agents.import_ova_to_pool.side_effect = AgentError("ova bad")
            with pytest.raises(OvaImportError):
                await pm.import_ova(
                    project_id,
                    PoolDestination(node_id=node_id, pool_uuid=pool_uuid),
                    UploadStream(declared_bytes=3, chunks=_chunks()),
                )

        async with db.transaction() as session:
            pm_none = PoolMediaCoordinator(session, None)
            img2 = await session.get(ImageVersion, img.id)
            assert img2 is not None
            img2.state = "UPLOADING"
            with pytest.raises(NodeUnavailableError):
                await pm_none.upload_image(img2, UploadStream(declared_bytes=3, chunks=_chunks()))
            with pytest.raises(NodeNotFoundError):
                from virtbyte_backend.repositories.nodes import NodeRepository
                from virtbyte_backend.services.images.pool_media import require_storage_node

                await require_storage_node(NodeRepository(session), uuid4())
    finally:
        await db.dispose()
