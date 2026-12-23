"""
Unit tests for ``VdsService``, ``ProvisioningPreflight``, and ``ManagementLayout``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import (
    ClusterNotFoundError,
    DuplicateError,
    InvalidRequestError,
    NetworkingConflictError,
    NodeUnavailableError,
    PlacementRefusedError,
    ProjectMissingError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    Cluster,
    ImageVersion,
    IsoImage,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    Project,
    StoragePolicy,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.schemas.provisioning import CandidatePair, VmSpec
from virtbyte_backend.schemas.vds import (
    DistributedPortGroupCreate,
    DistributedPortGroupUpdate,
    DistributedSwitchCreate,
    DistributedSwitchUpdate,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.management.layout import DiskLayout, ManagementLayout
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.facts import PlacementFacts
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.provisioning.preflight import ProvisioningPreflight
from virtbyte_backend.services.vds import VdsService
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN, CAPABILITY_RETAINED_DISKS
from virtbyte_contracts.commands import ExtraNicProfile, HardwareProfile
from virtbyte_contracts.networking import HostNetworkResult


async def test_vds_service_and_helpers_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, n1_id, n2_id = uuid4(), uuid4(), uuid4()
    audit = AuditContext(actor="op", request_id="r-vds")

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-vds"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=n1_id,
                        cluster_id=cluster_id,
                        name="n-vds1",
                        endpoint="https://10.0.0.41:8443",
                        certificate_sha256=b"v" * 32,
                        capabilities=[CAPABILITY_NETWORK_ADMIN],
                        last_seen_at=now,
                    ),
                    Node(
                        id=n2_id,
                        cluster_id=cluster_id,
                        name="n-vds2",
                        endpoint="https://10.0.0.42:8443",
                        certificate_sha256=b"w" * 32,
                        capabilities=[],
                        last_seen_at=now,
                    ),
                ]
            )

        agent = SimpleNamespace(
            define_network=AsyncMock(return_value=HostNetworkResult(network_uuid=uuid4(), name="vds0", active=True)),
            delete_network=AsyncMock(),
        )

        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            vds = VdsService(session, adm, agent, policy, clock)

            with pytest.raises(ClusterNotFoundError):
                await vds.create_switch(
                    DistributedSwitchCreate(cluster_id=uuid4(), name="bad", bridge_name="br0"),
                    audit=audit,
                )

            with pytest.raises(InvalidRequestError):
                await vds.create_switch(
                    DistributedSwitchCreate(
                        cluster_id=cluster_id,
                        name="badpg",
                        bridge_name="br0",
                        portgroups=[DistributedPortGroupCreate(name="bad", vlan_mode="access", vlan_id=None)],
                    ),
                    audit=audit,
                )

            sw = await vds.create_switch(
                DistributedSwitchCreate(
                    cluster_id=cluster_id,
                    name="vds-main",
                    description="Primary cluster switch",
                    bridge_name="br-vds0",
                    uplink_bond="bond0",
                    mtu=9000,
                    promiscuous_mode=True,
                    forged_transmits=True,
                    mac_changes=True,
                    reconcile_immediately=True,
                ),
                audit=audit,
            )
            assert sw.version == 1 and len(await vds.list_switches(cluster_id=cluster_id)) == 1

            updated = await vds.update_switch(
                sw.id,
                DistributedSwitchUpdate(
                    description=" ",
                    bridge_name="br-vds1",
                    uplink_bond="bond1",
                    mtu=1500,
                    promiscuous_mode=False,
                    forged_transmits=False,
                    mac_changes=False,
                ),
                audit=audit,
            )
            assert updated.version == 2 and updated.description is None

            pg = await vds.add_portgroup(
                sw.id,
                DistributedPortGroupCreate(
                    name="prod-vlan",
                    is_default=True,
                    vlan_mode="access",
                    vlan_id=100,
                    ingress_avg_kbps=1000,
                    ingress_peak_kbps=2000,
                    ingress_burst_kib=64,
                    egress_avg_kbps=1000,
                    egress_peak_kbps=2000,
                    egress_burst_kib=64,
                    trust_guest_rx_filters=True,
                ),
                audit=audit,
            )
            assert pg.vlan_id == 100

            pg_upd = await vds.update_portgroup(
                sw.id,
                pg.id,
                DistributedPortGroupUpdate(
                    clear_vlan=True,
                    vlan_mode="trunk",
                    trunk_vlans=[200, 200, 300],
                    native_vlan_id=200,
                    clear_qos=True,
                    ingress_avg_kbps=500,
                    ingress_peak_kbps=1000,
                    ingress_burst_kib=32,
                    egress_avg_kbps=500,
                    egress_peak_kbps=1000,
                    egress_burst_kib=32,
                    trust_guest_rx_filters=False,
                    is_default=True,
                ),
                audit=audit,
            )
            assert pg_upd.trunk_vlans == [200, 300]

            with pytest.raises(InvalidRequestError):
                await vds.update_portgroup(
                    sw.id, pg.id, DistributedPortGroupUpdate(vlan_mode="access", vlan_id=None), audit=audit
                )

            reconcile = await vds.reconcile_switch(sw.id, audit=audit)
            assert reconcile.synced_count == 1 and reconcile.failed_count == 1

            # Missing switch / pg + no-agent reconcile
            with pytest.raises(InvalidRequestError):
                await vds.update_switch(uuid4(), DistributedSwitchUpdate(mtu=1400), audit=audit)
            with pytest.raises(InvalidRequestError):
                await vds.delete_portgroup(sw.id, uuid4(), audit=audit)

            vds_no_agent = VdsService(session, adm, None, policy, clock)
            no_agent_res = await vds_no_agent.reconcile_switch(sw.id, audit=audit)
            assert no_agent_res.failed_count == 2

            # AgentError during reconcile + delete
            agent.define_network = AsyncMock(side_effect=AgentError("net err"))
            assert (await vds.reconcile_switch(sw.id, audit=audit)).failed_count == 2

            await vds.delete_portgroup(sw.id, pg.id, audit=audit)
            await vds.delete_switch(sw.id, audit=audit)

        # Duplicate switch & portgroup error translation
        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            vds = VdsService(session, adm, None, policy, clock)
            vds._vds.add_switch = AsyncMock(side_effect=DuplicateError("dup-sw"))  # type: ignore[method-assign]
            with pytest.raises(NetworkingConflictError):
                await vds.create_switch(
                    DistributedSwitchCreate(cluster_id=cluster_id, name="dup-sw", bridge_name="br0"),
                    audit=audit,
                )

            vds2 = VdsService(session, adm, None, policy, clock)
            sw_ok = await vds2.create_switch(
                DistributedSwitchCreate(cluster_id=cluster_id, name="sw-dup-pg", bridge_name="br0"),
                audit=audit,
            )
            vds2._vds.add_portgroup = AsyncMock(side_effect=DuplicateError("dup-pg"))  # type: ignore[method-assign]
            with pytest.raises(NetworkingConflictError):
                await vds2.add_portgroup(sw_ok.id, DistributedPortGroupCreate(name="dup-pg"), audit=audit)
    finally:
        await db.dispose()


async def test_preflight_and_management_layout_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id = uuid4(), uuid4(), uuid4()
    pool1_id, pool2_id, net_id = uuid4(), uuid4(), uuid4()
    vm_id, vm2_id, img_id, iso_id, pol_id, ret_disk_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    user_id = None

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-pf"))
            session.add(Project(id=project_id, name="p-pf", max_vms=1, max_vcpus=8, max_memory_bytes=16 << 30))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-pf",
                    endpoint="https://10.0.0.43:8443",
                    certificate_sha256=b"x" * 32,
                    capabilities=[],
                    last_seen_at=now,
                    host={"logical_cpus": 8, "memory_total_bytes": 16 << 30, "memory_available_bytes": 12 << 30},
                    hypervisor={"kvm_supported": True},
                )
            )
            await session.flush()
            session.add_all(
                [
                    StoragePool(
                        id=pool1_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="pf-pool1",
                        type="dir",
                        state="running",
                        capacity_bytes=200 << 30,
                        allocation_bytes=20 << 30,
                        available_bytes=180 << 30,
                        first_seen_at=now,
                    ),
                    StoragePool(
                        id=pool2_id,
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="pf-pool2",
                        type="netfs",
                        state="running",
                        capacity_bytes=200 << 30,
                        allocation_bytes=20 << 30,
                        available_bytes=180 << 30,
                        first_seen_at=now,
                    ),
                ]
            )
            session.add(
                Network(id=net_id, node_id=node_id, network_uuid=uuid4(), name="net-pf", active=True, first_seen_at=now)
            )
            session.add(StoragePolicy(id=pol_id, name="dir-only", description="", pool_types=["dir"]))
            session.add(
                ImageVersion(
                    id=img_id,
                    project_id=project_id,
                    name="ubuntu",
                    source_sha256="a" * 64,
                    source_bytes=100,
                    sha256="a" * 64,
                    file_bytes=100,
                    virtual_bytes=5 << 30,
                    source_format="qcow2",
                    artifact_path="a/ubuntu.qcow2",
                    state="READY",
                )
            )
            session.add(
                IsoImage(
                    id=iso_id, project_id=project_id, name="boot.iso", sha256="b" * 64, size_bytes=100, state="READY"
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedVm(
                        id=vm_id,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm-pf1",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        iso_image_id=iso_id,
                        adopted=True,
                        origin="provisioned",
                    ),
                    ManagedVm(
                        id=vm2_id,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="vm-pf2",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                        deleted_at=now,
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    VirtualDisk(
                        project_id=project_id,
                        vm_id=vm_id,
                        pool_id=pool1_id,
                        volume_name=f"virtbyte-{vm_id}-root.qcow2",
                        role="root",
                        slot=0,
                        capacity_bytes=5 << 30,
                        state="READY",
                    ),
                    VirtualDisk(
                        id=ret_disk_id,
                        project_id=project_id,
                        vm_id=vm2_id,
                        origin_vm_id=vm2_id,
                        pool_id=pool1_id,
                        volume_name=f"virtbyte-{vm2_id}-data1.qcow2",
                        role="data",
                        slot=1,
                        capacity_bytes=5 << 30,
                        state="RETAINED",
                    ),
                ]
            )
            session.add(
                NetworkPort(project_id=project_id, vm_id=vm_id, network_id=net_id, slot=0, mac="52:54:00:aa:00:10")
            )

        async with db.transaction() as session:
            pf = ProvisioningPreflight(
                session,
                PlacementFacts(ManagedVmRepository(session), StorageRepository(session), policy, clock),
                require_kvm=True,
            )
            with pytest.raises(ProjectMissingError):
                await pf.capacity(uuid4())
            cap = await pf.capacity(project_id)
            assert len(cap.nodes) == 1 and len(cap.pools) == 2

            with pytest.raises(ProjectMissingError):
                await pf.preflight(
                    uuid4(),
                    VmSpec(name="x", vcpus=1, memory_mib=512, disk_gib=10, image_version_id=None),
                    [],
                )

            # Preflight errors: quota exceeded (max_vms=1 already reached), missing image, too-small disk,
            # missing policy, missing attached disk, non-retained disk, candidate policy/retained mismatches
            res = await pf.preflight(
                project_id,
                VmSpec(
                    name="vm-new",
                    vcpus=1,
                    memory_mib=512,
                    disk_gib=2,
                    image_version_id=img_id,
                    storage_policy_id=uuid4(),
                    attached_disk_ids=[uuid4()],
                ),
                [CandidatePair(storage_pool_id=pool2_id, network_id=net_id)],
                owner_user_id=user_id,
            )
            assert res.ok is False and len(res.global_errors) >= 3

            # Non-matching policy + missing CAPABILITY_RETAINED_DISKS + netfs vs dir
            res2 = await pf.preflight(
                project_id,
                VmSpec(
                    name="vm-new2",
                    vcpus=1,
                    memory_mib=512,
                    disk_gib=10,
                    image_version_id=img_id,
                    storage_policy_id=pol_id,
                    attached_disk_ids=[ret_disk_id],
                ),
                [
                    CandidatePair(storage_pool_id=pool1_id, network_id=net_id),
                    CandidatePair(storage_pool_id=pool2_id, network_id=net_id),
                ],
            )
            assert res2.ok is False and len(res2.candidates) == 2

            # ManagementLayout: iso_source, owned_disk_pools, resolve_extra_nics, resolve_configure_attachments
            adm = Admission(session, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(freshness=policy, require_kvm=False), clock)
            layout_svc = ManagementLayout(session, adm, prov)
            vm = await session.get(ManagedVm, vm_id)
            node = await session.get(Node, node_id)
            pool1 = await session.get(StoragePool, pool1_id)
            assert vm is not None and node is not None and pool1 is not None

            iso_src = await layout_svc.iso_source(vm)
            assert iso_src is not None and iso_src.iso_id == iso_id

            session.add(
                VirtualDisk(
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool2_id,
                    volume_name=f"virtbyte-{vm_id}-data1.qcow2",
                    role="data",
                    slot=1,
                    capacity_bytes=2 << 30,
                    state="READY",
                )
            )
            await session.flush()
            owned_pools = await layout_svc.owned_disk_pools(vm)
            assert len(owned_pools) == 1

            # Extra NIC allocation on vm
            cfg = Configuration(
                vcpus=1,
                memory_mib=512,
                hardware=HardwareProfile(extra_nics=[ExtraNicProfile(model="virtio")]),
                attached_disk_ids=[ret_disk_id],
            )
            extra = await layout_svc.resolve_extra_nics(vm, cfg)
            assert len(extra) == 1

            with pytest.raises(NodeUnavailableError):
                await layout_svc.resolve_configure_attachments(
                    vm, node, DiskLayout(pool=pool1, data_disk_count=1, has_seed=False, attached_disks=[]), cfg
                )

            node.capabilities = [CAPABILITY_RETAINED_DISKS]
            attached = await layout_svc.resolve_configure_attachments(
                vm, node, DiskLayout(pool=pool1, data_disk_count=1, has_seed=False, attached_disks=[]), cfg
            )
            assert len(attached) == 1

            # Fence created by resolve_configure_attachments refuses cleanup of vm2
            vm2 = await session.get(ManagedVm, vm2_id)
            assert vm2 is not None
            await session.flush()
            with pytest.raises(PlacementRefusedError):
                await layout_svc.require_not_fenced(vm2)
    finally:
        await db.dispose()
