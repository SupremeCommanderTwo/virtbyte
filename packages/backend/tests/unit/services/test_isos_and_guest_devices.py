"""
Unit tests for ``IsoCoordinator`` and ``GuestAndDevicesCoordinator``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.errors import (
    HostDeviceConflictError,
    HostDeviceNotFoundError,
    InvalidRequestError,
    IsoNotFoundError,
    IsoStateError,
    NodeUnavailableError,
    ProjectNotFoundError,
    SecurityGroupNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import (
    Cluster,
    IsoImage,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    Project,
    SecurityGroup,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.extensions import (
    HostDeviceAttachRequest,
    HostDeviceDetachRequest,
    NicSecurityGroupUpdate,
)
from virtbyte_backend.schemas.storage_ops import IsoAttachRequest, IsoReserveRequest, IsoUrlPullRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.extensions.guest_devices import GuestAndDevicesCoordinator
from virtbyte_backend.services.extensions.port import ExtensionsSupport
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.storage_ops.isos import IsoLibraryCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_HOST_DEVICES,
    CAPABILITY_NETWORK_ADMIN,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.guest_device import HostDeviceActionSpec, HostDeviceInfo
from virtbyte_contracts.storage import VolumeEntry, VolumeUploadResult


async def test_iso_coordinator_paths(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id, vm_id, pool_id, net_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool_uuid = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-iso"))
            session.add(Project(id=project_id, name="p-iso"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-iso",
                    endpoint="https://10.0.0.12:8443",
                    certificate_sha256=b"i" * 32,
                    capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_CONFIGURE, CAPABILITY_STORAGE_ADMIN],
                    last_seen_at=now,
                    host={"logical_cpus": 4, "memory_total_bytes": 8 << 30, "memory_available_bytes": 8 << 30},
                    hypervisor={"kvm_supported": True},
                )
            )
            await session.flush()
            session.add(
                StoragePool(
                    id=pool_id,
                    node_id=node_id,
                    pool_uuid=pool_uuid,
                    name="iso-pool",
                    type="dir",
                    state="active",
                    capacity_bytes=50 << 30,
                    allocation_bytes=0,
                    available_bytes=50 << 30,
                    first_seen_at=now,
                )
            )
            session.add(
                Network(
                    id=net_id, node_id=node_id, network_uuid=uuid4(), name="net-iso", active=True, first_seen_at=now
                )
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-iso",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add(
                VirtualDisk(
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool_id,
                    volume_name=f"virtbyte-{vm_id}-root.qcow2",
                    role="root",
                    slot=0,
                    capacity_bytes=5 << 30,
                    state="READY",
                )
            )
            session.add(
                NetworkPort(project_id=project_id, vm_id=vm_id, network_id=net_id, slot=0, mac="52:54:00:aa:00:01")
            )

        payload = b"ISO-DATA"
        import hashlib

        digest = hashlib.sha256(payload).hexdigest()
        upload_ok = VolumeUploadResult(
            volume=VolumeEntry(name="debian.iso", capacity_bytes=len(payload), allocation_bytes=len(payload)),
            sha256=digest,
            file_bytes=len(payload),
            virtual_bytes=len(payload),
            source_format="raw",
        )
        agents = SimpleNamespace(
            upload_pool_volume_content=AsyncMock(return_value=upload_ok),
            pull_pool_volume_from_url=AsyncMock(return_value=upload_ok),
            delete_pool_volume=AsyncMock(),
        )
        store = ImageStore(tmp_path / "artifacts")

        async def _chunks(data: bytes = payload) -> AsyncIterator[bytes]:
            yield data

        def _make_coord(sess: AsyncSession) -> IsoLibraryCoordinator:
            adm = Admission(sess, policy, clock)
            adm.guest_state = AsyncMock(return_value="stopped")  # type: ignore[method-assign]
            comp = ComputeService(sess, adm, policy, clock)
            prov = ProvisioningService(
                sess,
                adm,
                PlacementPolicy(freshness=policy, require_kvm=False),
                clock,
            )
            mgmt = ManagementService(sess, adm, comp, prov, clock)
            support = StorageSupport(NodeRepository(sess), agents, store)
            return IsoLibraryCoordinator(sess, adm, mgmt, support)

        async with db.transaction() as session:
            coord = _make_coord(session)
            with pytest.raises(ProjectNotFoundError):
                await coord.reserve_iso(
                    uuid4(), IsoReserveRequest(name="d.iso", sha256=digest, size_bytes=len(payload))
                )

            # Store-backed ISO reserve + upload + wrong hash + attach + delete
            iso_store = await coord.reserve_iso(
                project_id, IsoReserveRequest(name="store.iso", sha256=digest, size_bytes=len(payload))
            )
            with pytest.raises(IsoNotFoundError):
                await coord.upload_iso(project_id, uuid4(), _chunks(), len(payload))
            with pytest.raises(InvalidRequestError, match="Content-Length"):
                await coord.upload_iso(project_id, iso_store.id, _chunks(), len(payload) + 1)
            row = await session.get(IsoImage, iso_store.id)
            assert row is not None
            row.state = "UPLOADING"
            ready_store = await coord.upload_iso(project_id, iso_store.id, _chunks(), len(payload))
            assert ready_store.state == "READY"
            with pytest.raises(IsoStateError):
                await coord.upload_iso(project_id, iso_store.id, _chunks(), len(payload))

            # Pool-backed ISO upload
            iso_pool = await coord.reserve_iso(
                project_id,
                IsoReserveRequest(
                    name="pool.iso",
                    sha256=digest,
                    size_bytes=len(payload),
                    node_id=node_id,
                    pool_uuid=pool_uuid,
                ),
            )
            ready_pool = await coord.upload_iso(project_id, iso_pool.id, _chunks(), len(payload))
            assert ready_pool.state == "READY"

            # Pool-backed URL pull + attach to stopped VM + delete
            pulled = await coord.pull_iso_from_url(
                project_id,
                IsoUrlPullRequest(
                    name="deb", node_id=node_id, pool_uuid=pool_uuid, source_url="https://example.com/deb.iso"
                ),
            )
            assert pulled.state == "READY"
            assert len(await coord.list_isos(project_id)) == 3

            accepted = await coord.attach_iso(
                project_id,
                vm_id,
                body=IsoAttachRequest(iso_image_id=pulled.id, expected_generation=1),
                context=OperationContext("op", "r1", "iso-att-1"),
            )
            assert accepted.replayed is False
            replay = await coord.attach_iso(
                project_id,
                vm_id,
                body=IsoAttachRequest(iso_image_id=pulled.id, expected_generation=1),
                context=OperationContext("op", "r1", "iso-att-1"),
            )
            assert replay.replayed is True

            await coord.delete_iso(project_id, iso_store.id)
            await coord.delete_iso(project_id, ready_pool.id)
            with pytest.raises(IsoNotFoundError):
                await coord.delete_iso(project_id, uuid4())
    finally:
        await db.dispose()


async def test_guest_and_devices_coordinator_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    freshness = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id, vm_id, vm2_id, net_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-ext"))
            session.add(Project(id=project_id, name="p-ext"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-ext",
                    endpoint="https://10.0.0.13:8443",
                    certificate_sha256=b"e" * 32,
                    capabilities=[CAPABILITY_HOST_DEVICES, CAPABILITY_NETWORK_ADMIN],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add(
                Network(id=net_id, node_id=node_id, network_uuid=uuid4(), name="n-br", active=True, first_seen_at=now)
            )
            session.add(SecurityGroup(project_id=project_id, name="sg-web", rules=[]))
            session.add_all(
                [
                    ManagedVm(
                        id=vm_id,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm-e1",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                    ManagedVm(
                        id=vm2_id,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm-e2",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                ]
            )
            await session.flush()
            session.add(
                NetworkPort(project_id=project_id, vm_id=vm_id, network_id=net_id, slot=0, mac="52:54:00:cc:00:01")
            )
            _ = freshness

        pci_info = HostDeviceInfo(
            name="pci_0000_01_00_0",
            capability="pci",
            vendor_id="0x10de",
            product_id="0x2684",
            pci_domain="0x0000",
            pci_bus="0x01",
            pci_slot="0x00",
            pci_function="0x0",
            driver="nvidia",
            iommu_group=1,
        )
        agents = SimpleNamespace(
            list_host_devices=AsyncMock(return_value=[pci_info]),
            manage_host_device=AsyncMock(),
            attach_domain_host_device=AsyncMock(),
            detach_domain_host_device=AsyncMock(),
            bind_nic_security_group=AsyncMock(),
        )

        async with db.transaction() as session:
            repo = ExtensionsRepository(session)
            support = ExtensionsSupport(repo, agents)
            coord = GuestAndDevicesCoordinator(repo, support, clock)

            synced = await coord.sync_host_devices(node_id, capability="pci")
            assert len(synced) == 1
            assert len(await coord.list_host_devices(node_id)) == 1
            dev_id = synced[0].id

            with pytest.raises(HostDeviceNotFoundError):
                await coord.manage_host_device_driver(node_id, "missing", HostDeviceActionSpec(action="detach"))
            detached = await coord.manage_host_device_driver(
                node_id, "pci_0000_01_00_0", HostDeviceActionSpec(action="detach")
            )
            assert detached.detached_from_host is True
            reattached = await coord.manage_host_device_driver(
                node_id, "pci_0000_01_00_0", HostDeviceActionSpec(action="reattach")
            )
            assert reattached.detached_from_host is False

            with pytest.raises(HostDeviceNotFoundError):
                await coord.attach_vm_host_device(project_id, vm_id, HostDeviceAttachRequest(device_id=uuid4()))
            attached = await coord.attach_vm_host_device(
                project_id, vm_id, HostDeviceAttachRequest(device_id=dev_id, detach_host_driver=True)
            )
            assert attached.vm_id == vm_id

            with pytest.raises(HostDeviceConflictError):
                await coord.attach_vm_host_device(project_id, vm2_id, HostDeviceAttachRequest(device_id=dev_id))

            with pytest.raises(HostDeviceNotFoundError):
                await coord.detach_vm_host_device(project_id, vm2_id, HostDeviceDetachRequest(device_id=dev_id))
            released = await coord.detach_vm_host_device(
                project_id, vm_id, HostDeviceDetachRequest(device_id=dev_id, reattach_host_driver=True)
            )
            assert released.vm_id is None

            # NIC security groups
            assert len(await coord.list_vm_nics(project_id, vm_id)) == 1
            with pytest.raises(VmNotFoundError):
                await coord.list_vm_nics(project_id, uuid4())
            with pytest.raises(InvalidRequestError, match="no NIC with MAC"):
                await coord.bind_nic_security_group(project_id, vm_id, "52:54:00:ff:ff:ff", NicSecurityGroupUpdate())
            with pytest.raises(SecurityGroupNotFoundError):
                await coord.bind_nic_security_group(
                    project_id, vm_id, "52:54:00:cc:00:01", NicSecurityGroupUpdate(security_group_name="missing")
                )

            bound = await coord.bind_nic_security_group(
                project_id, vm_id, "52:54:00:cc:00:01", NicSecurityGroupUpdate(security_group_name="sg-web")
            )
            assert bound.security_group_name == "sg-web"

            # AgentError wraps as NodeUnavailableError
            agents.bind_nic_security_group.side_effect = AgentError("agent fail")
            with pytest.raises(NodeUnavailableError):
                await coord.bind_nic_security_group(
                    project_id, vm_id, "52:54:00:cc:00:01", NicSecurityGroupUpdate(security_group_name="sg-web")
                )
    finally:
        await db.dispose()
