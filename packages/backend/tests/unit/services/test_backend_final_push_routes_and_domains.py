"""
Additional unit tests targeting remaining missed lines across routes, domain planners, services, and workers.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resilience import (
    AffinitySpec,
    ClusterSnapshot,
    NodeSnapshot,
    compute_drs_plan,
    respects_rules,
)
from virtbyte_backend.domain.resource_access import ResourceRef
from virtbyte_backend.domain.sdrs import AffinityRuleFact, DiskPlacement, PoolMetrics
from virtbyte_backend.domain.sdrs_planner import SdrsOptions, _SdrsPlanner, recommend_sdrs_moves
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    BackupNotFoundError,
    BackupStateError,
    ConfirmationError,
    ContentLibrarySyncError,
    HostDeviceConflictError,
    HostDeviceNotFoundError,
    InvalidRequestError,
    NodeUnavailableError,
    NotAuthorizedError,
    QuotaExceededError,
    SnapshotLimitError,
    SnapshotNameTakenError,
    SnapshotNotFoundError,
    VirtualNetworkNotFoundError,
    VmStateError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.routes.enterprise import (
    get_billing_rates,
    get_project_metering,
    list_identity_providers,
    revoke_object_acl,
)
from virtbyte_backend.routes.nodes import retry_held_task_operator
from virtbyte_backend.routes.resilience.cluster_resilience import (
    apply_all_drs_recommendations,
    apply_drs_recommendation,
    list_drs_recommendations,
    list_ha_events,
)
from virtbyte_backend.routes.storage.datastore_clusters import (
    apply_all_sdrs_recommendations,
    create_storage_affinity_rule,
    delete_storage_affinity_rule,
    dismiss_sdrs_recommendation,
    remove_datastore_cluster_member,
)
from virtbyte_backend.routes.storage.pools import (
    delete_storage_pool,
    list_storage_policies,
    reconcile_cluster_pools,
    refresh_storage_pool,
)
from virtbyte_backend.routes.vapps import (
    get_vapp,
    list_vapps,
    preview_vapp_plan,
    snapshot_vapp,
    start_vapp,
    stop_vapp,
)
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.schemas.nodes import OperatorTaskActionRequest
from virtbyte_backend.schemas.storage_ops import CreateStoragePoolRequest
from virtbyte_backend.services.backups.creation import _collect_backup_disks, clean_backup_label, replayed_backup
from virtbyte_backend.services.backups.service import BackupService
from virtbyte_backend.services.extensions.guest_devices import GuestAndDevicesCoordinator
from virtbyte_backend.services.libraries.catalog import CatalogSyncAndImport
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.networking.security_bonds import SecurityAndBondCoordinator, _delete_remote_bond
from virtbyte_backend.services.snapshots import SnapshotService
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_backend.services.storage_ops.shared_pools import (
    PoolDefinition,
    apply_pool_on_node,
    create_shared_cluster_pool,
    delete_shared_cluster_pool,
)
from virtbyte_backend.services.storage_ops.shared_pools import (
    reconcile_cluster_pools as reconcile_shared_pools,
)
from virtbyte_backend.services.vm_dispatch import BulkVmExecutor, verify_tag_target_access
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_contracts.agent import (
    CAPABILITY_HOST_DEVICES,
    CAPABILITY_NETWORK_ADMIN,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_STORAGE_ADMIN,
)
from virtbyte_contracts.events import HypervisorEvent
from virtbyte_contracts.storage import StoragePoolCreateSpec

pytestmark = pytest.mark.asyncio


def _principal(*, admin: bool = False) -> Principal:
    """
    Build a test ``Principal`` instance.

    :param admin: whether platform admin privileges are set.
    :return: Test ``Principal``.
    """
    return Principal(
        user_id=uuid4(),
        display_name="tester",
        platform_admin=admin,
    )


async def test_domain_planners_and_thin_routes_gaps() -> None:
    """
    Exercise remaining branches in resilience/sdrs planners and route wrappers.
    """
    n1, n2, n3 = uuid4(), uuid4(), uuid4()
    vm1, vm2 = uuid4(), uuid4()

    # resilience.py: compute_drs_plan with < 2 eligible nodes and respects_rules branches
    single_cluster = ClusterSnapshot(
        nodes=[
            NodeSnapshot(n1, "n1", True, False, 8, 16 << 30, 2, 4 << 30),
            NodeSnapshot(n2, "n2", True, True, 8, 16 << 30, 0, 0),
        ],
        vms=[],
        rules=[],
    )
    assert compute_drs_plan(single_cluster, target_imbalance_percent=10) == (0.0, [])

    rules = [
        AffinitySpec("vm_to_host_must", frozenset({vm1}), frozenset({n1})),
        AffinitySpec("vm_anti_affinity", frozenset({vm1, vm2}), frozenset()),
        AffinitySpec("vm_affinity", frozenset({vm1, vm2}), frozenset()),
    ]
    assert not respects_rules(vm1, n2, {vm1: n1, vm2: n3}, rules)
    anti_only = [AffinitySpec("vm_anti_affinity", frozenset({vm1, vm2}), frozenset())]
    assert not respects_rules(vm1, n2, {vm1: n1, vm2: n2}, anti_only)
    aff_only = [AffinitySpec("vm_affinity", frozenset({vm1, vm2}), frozenset())]
    assert not respects_rules(vm1, n1, {vm1: n2, vm2: n3}, aff_only)
    assert respects_rules(vm1, n3, {vm1: n3, vm2: n3}, aff_only)

    # sdrs_planner.py: max_recommendations cap, maintenance skip, disabled rules, anti-affinity, moved skip
    p1, p2, p3 = uuid4(), uuid4(), uuid4()
    d1, d2, d3 = uuid4(), uuid4(), uuid4()
    pools = [
        PoolMetrics(p1, n1, "p1", "dir", 100 << 30, 80 << 30, 0, maintenance_mode=True),
        PoolMetrics(p2, n1, "p2", "dir", 100 << 30, 90 << 30, 0, maintenance_mode=False),
        PoolMetrics(p3, n1, "p3", "dir", 100 << 30, 95 << 30, 0, maintenance_mode=False),
    ]
    disks = [
        DiskPlacement(d1, vm1, n1, p1, 10 << 30, "d1.qcow2"),
        DiskPlacement(d2, vm1, n1, p2, 10 << 30, "d2.qcow2"),
        DiskPlacement(d3, vm2, n1, p2, 10 << 30, "d3.qcow2"),
    ]
    sdrs_rules = [
        AffinityRuleFact("vm_anti_affinity", (vm1, vm2), enabled=False),
        AffinityRuleFact("vmdk_anti_affinity", (vm1,), enabled=True),
        AffinityRuleFact("vm_anti_affinity", (vm1, vm2), enabled=True),
    ]
    assert recommend_sdrs_moves(pools, disks, sdrs_rules, SdrsOptions(max_recommendations=1))
    assert recommend_sdrs_moves(pools, disks, sdrs_rules, SdrsOptions(max_recommendations=0)) == []

    planner = _SdrsPlanner(pools[1:], disks[1:], SdrsOptions(max_recommendations=4))
    planner._moved.add(d3)
    planner._separate_group([disks[1], DiskPlacement(d3, vm1, n1, p2, 10 << 30, "d3.qcow2")])

    # Thin routes: cluster_resilience, enterprise, datastore_clusters, pools, nodes, vapps
    cluster_id, project_id, dc_id, pool_uuid, rule_id, rec_id, acl_id, task_id, vapp_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    woken: list[TaskAccepted] = []
    res_svc: Any = SimpleNamespace(
        list_ha_events=AsyncMock(return_value=[]),
        list_drs_recommendations=AsyncMock(return_value=[]),
        apply_drs_recommendation=AsyncMock(return_value=SimpleNamespace(migration_id=uuid4(), vm_id=vm1)),
        apply_all_drs_recommendations=AsyncMock(
            return_value=[SimpleNamespace(status="applied", migration_id=uuid4(), vm_id=vm1)]
        ),
    )
    admin = _principal(admin=True)
    assert await list_ha_events(cluster_id, res_svc) == []
    assert await list_drs_recommendations(cluster_id, res_svc) == []
    await apply_drs_recommendation(cluster_id, rec_id, admin, res_svc, "req-1", "key-1", woken.append)
    await apply_all_drs_recommendations(cluster_id, admin, res_svc, "req-2", "key-2", woken.append)
    assert len(woken) == 2

    non_admin = _principal(admin=False)
    ent_projects: Any = SimpleNamespace(require_acl_manager=AsyncMock())
    ent_svc: Any = SimpleNamespace(
        list_providers=AsyncMock(return_value=[]),
        list_object_permissions=AsyncMock(return_value=[]),
        revoke_object_permission=AsyncMock(),
    )
    tenancy_svc: Any = SimpleNamespace(
        get_overview=AsyncMock(return_value=SimpleNamespace()),
        get_rate=AsyncMock(return_value=SimpleNamespace()),
    )
    assert await list_identity_providers(ent_svc) == []
    await revoke_object_acl(project_id, acl_id, non_admin, ent_projects, ent_svc)
    ent_projects.require_acl_manager.assert_awaited_once_with(non_admin, project_id, "vm", acl_id)
    await get_project_metering(project_id, tenancy_svc)
    await get_billing_rates(tenancy_svc, project_id)

    dc_svc: Any = SimpleNamespace(
        remove_member=AsyncMock(),
        create_affinity_rule=AsyncMock(return_value=SimpleNamespace()),
        delete_affinity_rule=AsyncMock(),
        apply_all_recommendations=AsyncMock(
            return_value=[SimpleNamespace(status="APPLIED", task_id=uuid4(), vm_id=vm1)]
        ),
        dismiss_recommendation=AsyncMock(return_value=SimpleNamespace()),
    )
    await remove_datastore_cluster_member(dc_id, n1, dc_svc)
    await create_storage_affinity_rule(dc_id, MagicMock(), dc_svc)
    await delete_storage_affinity_rule(dc_id, rule_id, dc_svc)
    await apply_all_sdrs_recommendations(dc_id, admin, dc_svc, "req-3", woken.append)
    await dismiss_sdrs_recommendation(dc_id, rec_id, dc_svc)
    assert len(woken) == 3

    pool_svc: Any = SimpleNamespace(
        refresh_pool=AsyncMock(return_value=SimpleNamespace()),
        delete_pool=AsyncMock(),
        reconcile_cluster_pools=AsyncMock(return_value=[]),
        list_policies=AsyncMock(return_value=[]),
    )
    await refresh_storage_pool(n1, pool_uuid, pool_svc)
    await delete_storage_pool(n1, pool_uuid, pool_svc, all_nodes=True)
    assert await reconcile_cluster_pools(cluster_id, pool_svc) == []
    assert await list_storage_policies(pool_svc) == []

    recovery_svc: Any = SimpleNamespace(
        operator_retry_task=AsyncMock(
            return_value=TaskAccepted(task_id=task_id, vm_id=vm1, task_url="/x", replayed=False)
        )
    )
    await retry_held_task_operator(
        task_id, OperatorTaskActionRequest(reason="retry now"), admin, recovery_svc, "req-4", "key-4", woken.append
    )
    assert len(woken) == 4

    accepted_stub = TaskAccepted(task_id=uuid4(), vm_id=vm1, task_url="/vapp", replayed=False)
    vapp_svc: Any = SimpleNamespace(
        list_vapps=AsyncMock(return_value=[]),
        get_vapp=AsyncMock(return_value=SimpleNamespace()),
        preview_plan=AsyncMock(return_value=[]),
        execute_action=AsyncMock(return_value=(SimpleNamespace(), [accepted_stub])),
    )
    exec_stub: Any = MagicMock()
    assert await list_vapps(project_id, vapp_svc) == []
    await get_vapp(project_id, vapp_id, vapp_svc)
    assert await preview_vapp_plan(project_id, vapp_id, vapp_svc, "start") == []
    await start_vapp(project_id, vapp_id, non_admin, vapp_svc, exec_stub, "r1", "k1", woken.append)
    await stop_vapp(project_id, vapp_id, non_admin, vapp_svc, exec_stub, "r2", "k2", woken.append)
    await snapshot_vapp(project_id, vapp_id, non_admin, vapp_svc, exec_stub, "r3", "k3", woken.append)
    assert len(woken) == 7


async def test_services_and_event_watcher_error_gaps(database_url: str) -> None:
    """
    Cover error branches across guest_devices, security_bonds, shared_pools, backups, snapshots, catalog, watcher.

    :param database_url: ephemeral PostgreSQL database URL fixture.
    """
    project_id, vm_id, node_id, dev_id, bond_id, snap_id, backup_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    node: Any = SimpleNamespace(
        id=node_id,
        cluster_id=uuid4(),
        endpoint="https://h1:8443",
        certificate_sha256=b"pin",
        capabilities=[
            CAPABILITY_HOST_DEVICES,
            CAPABILITY_NETWORK_ADMIN,
            CAPABILITY_STORAGE_ADMIN,
            CAPABILITY_ONLINE_OPS,
        ],
        revoked=False,
    )
    vm: Any = SimpleNamespace(
        id=vm_id,
        project_id=project_id,
        node_id=node_id,
        owner_user_id=uuid4(),
        libvirt_uuid=uuid4(),
        name="vm-1",
        vcpus=2,
        memory_bytes=1 << 30,
        hardware={},
        generation=1,
        adopted=True,
        deleted_at=None,
        origin="provisioned",
    )

    # 1. GuestAndDevicesCoordinator error paths
    agent_err = AgentError("boom")
    support: Any = SimpleNamespace(
        require_node=AsyncMock(return_value=node),
        require_agent=MagicMock(
            return_value=SimpleNamespace(
                list_host_devices=AsyncMock(side_effect=agent_err),
                manage_host_device=AsyncMock(side_effect=agent_err),
                attach_domain_host_device=AsyncMock(side_effect=agent_err),
                detach_domain_host_device=AsyncMock(side_effect=agent_err),
            )
        ),
        vm_and_node=AsyncMock(return_value=(vm, node)),
    )
    gd_repo: Any = SimpleNamespace(
        find_host_device=AsyncMock(return_value=None),
        find_host_device_by_id=AsyncMock(return_value=None),
    )
    gd_svc = GuestAndDevicesCoordinator(gd_repo, support, lambda: datetime.now(UTC))

    with pytest.raises(NodeUnavailableError):
        await gd_svc.sync_host_devices(node_id)
    with pytest.raises(HostDeviceNotFoundError):
        await gd_svc.manage_host_device_driver(node_id, "pci_0000_00_02_0", MagicMock(action="detach"))
    gd_repo.find_host_device = AsyncMock(return_value=SimpleNamespace(node_id=node_id, device_name="pci_x"))
    with pytest.raises(NodeUnavailableError):
        await gd_svc.manage_host_device_driver(node_id, "pci_x", MagicMock(action="reattach"))

    with pytest.raises(HostDeviceNotFoundError):
        await gd_svc.attach_vm_host_device(project_id, vm_id, MagicMock(device_id=dev_id))
    gd_repo.find_host_device_by_id = AsyncMock(
        return_value=SimpleNamespace(node_id=node_id, vm_id=uuid4(), device_name="pci_x")
    )
    with pytest.raises(HostDeviceConflictError):
        await gd_svc.attach_vm_host_device(project_id, vm_id, MagicMock(device_id=dev_id))

    gd_repo.find_host_device_by_id = AsyncMock(
        return_value=SimpleNamespace(
            node_id=node_id,
            vm_id=vm_id,
            device_name="pci_0000_01_00_0",
            capability="pci",
            pci_domain="0x0000",
            pci_bus="0x01",
            pci_slot="0x00",
            pci_function="0x0",
            vendor_id=None,
            product_id=None,
            detached_from_host=True,
        )
    )
    with pytest.raises(NodeUnavailableError):
        await gd_svc.detach_vm_host_device(
            project_id,
            vm_id,
            SimpleNamespace(device_id=dev_id, reattach_host_driver=True),  # type: ignore[arg-type]
        )
    gd_repo.find_host_device_by_id = AsyncMock(return_value=SimpleNamespace(node_id=node_id, vm_id=uuid4()))
    with pytest.raises(HostDeviceNotFoundError):
        await gd_svc.detach_vm_host_device(
            project_id,
            vm_id,
            SimpleNamespace(device_id=dev_id, reattach_host_driver=True),  # type: ignore[arg-type]
        )

    # 2. SecurityAndBondCoordinator + _delete_remote_bond
    await _delete_remote_bond(None, None, "bond0")
    await _delete_remote_bond(MagicMock(), SimpleNamespace(revoked=True), "bond0")  # type: ignore[arg-type]
    with pytest.raises(NodeUnavailableError):
        await _delete_remote_bond(
            SimpleNamespace(delete_bond=AsyncMock(side_effect=agent_err)),
            SimpleNamespace(revoked=False, endpoint="https://h1:8443", certificate_sha256=b"p"),  # type: ignore[arg-type]
            "bond0",
        )
    admission_stub: Any = SimpleNamespace(require_fresh=MagicMock())
    bond_agent: Any = SimpleNamespace(define_bond=AsyncMock(side_effect=agent_err))
    bond_svc = SecurityAndBondCoordinator(MagicMock(), admission_stub, bond_agent)
    bond_svc._nodes = SimpleNamespace(get=AsyncMock(return_value=node))  # type: ignore[assignment]
    bond_svc._repo = SimpleNamespace(  # type: ignore[assignment]
        lock_bond=AsyncMock(return_value=None),
        find_bond_by_node_and_name=AsyncMock(return_value=None),
    )
    with pytest.raises(VirtualNetworkNotFoundError):
        await bond_svc.delete_bond(bond_id)
    with pytest.raises(InvalidRequestError):
        await bond_svc.create_bond(
            SimpleNamespace(  # type: ignore[arg-type]
                node_id=node_id,
                name="bad bond!",
                mode="802.3ad",
                members=["eth0"],
                mtu=1500,
                miimon_ms=100,
                ipv4_cidr=None,
            ),
        )
    with pytest.raises(NodeUnavailableError):
        await bond_svc.create_bond(
            SimpleNamespace(  # type: ignore[arg-type]
                node_id=node_id,
                name="bond0",
                mode="802.3ad",
                members=["eth0", "eth1"],
                mtu=1500,
                miimon_ms=100,
                ipv4_cidr=None,
            ),
        )

    # 3. shared_pools helpers
    pool_spec = StoragePoolCreateSpec(
        name="nfs-shared",
        pool_type="netfs",
        target_path="/mnt/nfs",
        source_host="10.0.0.5",
        source_path="/export/vms",
    )
    ops_stub: Any = SimpleNamespace(
        list_cluster_nodes=AsyncMock(return_value=[]),
        list_managed_by_shared_key=AsyncMock(return_value=[SimpleNamespace(node_id=uuid4(), libvirt_uuid=uuid4())]),
        delete_managed_pool=AsyncMock(),
        list_cluster_shared_pools=AsyncMock(return_value=[]),
    )
    failing_client: Any = SimpleNamespace(
        define_storage_pool=AsyncMock(side_effect=agent_err),
        delete_storage_pool=AsyncMock(side_effect=agent_err),
    )
    with pytest.raises(NodeUnavailableError):
        await apply_pool_on_node(
            ops_stub, failing_client, node, PoolDefinition(pool_spec, node.cluster_id, "k", datetime.now(UTC))
        )
    with pytest.raises(InvalidRequestError):
        await create_shared_cluster_pool(
            ops_stub,
            failing_client,
            CreateStoragePoolRequest.model_construct(
                cluster_id=None,
                shared=True,
                name="nfs1",
                pool_type="netfs",
                target_path="/mnt/nfs1",
                source_host="10.0.0.5",
                source_path="/exports/a",
            ),
            None,
        )
    with pytest.raises(NodeUnavailableError):
        await create_shared_cluster_pool(
            ops_stub,
            failing_client,
            CreateStoragePoolRequest(
                cluster_id=uuid4(),
                shared=True,
                name="nfs1",
                pool_type="netfs",
                target_path="/mnt/nfs1",
                source_host="10.0.0.5",
                source_path="/exports/a",
            ),
            None,
        )
    anchor_no_key: Any = SimpleNamespace(cluster_id=None, shared_key=None)
    await delete_shared_cluster_pool(ops_stub, failing_client, {}, anchor_no_key)
    anchor_with_key: Any = SimpleNamespace(cluster_id=uuid4(), shared_key="netfs://10.0.0.5:2049/export/vms")
    await delete_shared_cluster_pool(ops_stub, failing_client, {}, anchor_with_key)
    ops_stub.delete_managed_pool.assert_awaited()
    assert await reconcile_shared_pools(ops_stub, failing_client, uuid4(), None) == []

    # 4. backups/creation.py & service.py error paths
    with pytest.raises(InvalidRequestError):
        clean_backup_label("   ")
    replayed_task: Any = SimpleNamespace(
        id=uuid4(),
        vm_id=vm_id,
        project_id=project_id,
        command={"backup": {"backup_id": str(backup_id)}},
    )
    assert replayed_backup(replayed_task).replayed
    vms_repo: Any = SimpleNamespace(disks=AsyncMock(return_value=[SimpleNamespace(role="iso", state="READY")]))
    st_repo: Any = SimpleNamespace(pool=AsyncMock(return_value=None))
    with pytest.raises(BackupStateError, match="no ready root disk"):
        await _collect_backup_disks(vms_repo, st_repo, vm)
    vms_repo.disks = AsyncMock(return_value=[SimpleNamespace(role="root", state="CREATING", volume_name="v.qcow2")])
    with pytest.raises(BackupStateError, match="not ready"):
        await _collect_backup_disks(vms_repo, st_repo, vm)
    vms_repo.disks = AsyncMock(
        return_value=[SimpleNamespace(role="root", state="READY", volume_name="v.qcow2", pool_id=uuid4())]
    )
    with pytest.raises(BackupStateError, match="unavailable"):
        await _collect_backup_disks(vms_repo, st_repo, vm)

    bsvc = BackupService(MagicMock(), MagicMock(), MagicMock(), lambda: datetime.now(UTC))
    bsvc._backups = SimpleNamespace(lock=AsyncMock(return_value=None))  # type: ignore[assignment]
    with pytest.raises(BackupNotFoundError):
        await bsvc._lock_backup(project_id, vm_id, backup_id)
    bsvc._admission = SimpleNamespace(  # type: ignore[assignment]
        lock_vm=AsyncMock(return_value=vm),
        replayed=AsyncMock(return_value=None),
    )
    bsvc._backups = SimpleNamespace(  # type: ignore[assignment]
        lock=AsyncMock(return_value=SimpleNamespace(id=backup_id, name="b1", state="CREATING"))
    )
    with pytest.raises(ConfirmationError):
        await bsvc.restore(
            VmRef(project_id, vm_id),
            backup_id,
            body=SimpleNamespace(expected_generation=1, confirmation_name="wrong"),  # type: ignore[arg-type]
            context=OperationContext("u", "r", "k"),
        )
    with pytest.raises(BackupStateError):
        await bsvc.restore(
            VmRef(project_id, vm_id),
            backup_id,
            body=SimpleNamespace(expected_generation=1, confirmation_name="b1"),  # type: ignore[arg-type]
            context=OperationContext("u", "r", "k"),
        )
    with pytest.raises(BackupStateError):
        await bsvc.delete(
            VmRef(project_id, vm_id),
            backup_id,
            expected_generation=1,
            context=OperationContext("u", "r", "k"),
        )

    # 5. snapshots.py error paths & delete_all
    ssvc = SnapshotService(MagicMock(), MagicMock(), MagicMock(), lambda: datetime.now(UTC))
    with pytest.raises(InvalidRequestError):
        await ssvc.create(
            project_id,
            vm_id,
            body=SimpleNamespace(include_memory=True, live=False, name="s1", description=None),  # type: ignore[arg-type]
            context=OperationContext("u", "r", "k"),
        )
    ssvc._admission = SimpleNamespace(  # type: ignore[assignment]
        guest_state=AsyncMock(return_value="stopped"),
        require_user_quota=AsyncMock(),
    )
    with pytest.raises(NodeUnavailableError):
        await ssvc._require_snapshot_state(vm, SimpleNamespace(capabilities=()), True)  # type: ignore[arg-type]
    with pytest.raises(VmStateError):
        await ssvc._require_snapshot_state(vm, node, True)
    ssvc._enterprise = SimpleNamespace(  # type: ignore[assignment]
        project_footprint=AsyncMock(return_value=(0, 0, 0, 0, 10 << 30, 0))
    )
    with pytest.raises(QuotaExceededError):
        await ssvc._require_snapshot_quota(
            SimpleNamespace(id=project_id, max_snapshot_bytes=1 << 30),  # type: ignore[arg-type]
            vm,
            True,
        )
    ssvc._snapshots = SimpleNamespace(  # type: ignore[assignment]
        count=AsyncMock(return_value=100),
        name_taken=AsyncMock(return_value=True),
        lock=AsyncMock(return_value=None),
        of_vm=AsyncMock(return_value=[]),
        delete=AsyncMock(),
    )
    with pytest.raises(SnapshotLimitError):
        await ssvc._require_room(vm, "s1")
    ssvc._snapshots.count = AsyncMock(return_value=0)  # type: ignore[method-assign]
    with pytest.raises(SnapshotNameTakenError):
        await ssvc._require_room(vm, "s1")
    with pytest.raises(SnapshotNotFoundError):
        await ssvc._find(vm, snap_id)
    res_empty = await ssvc.delete_all(project_id, vm_id, expected_generation=1, context=OperationContext("u", "r", "k"))
    assert res_empty.remaining_count == 0

    # 6. vm_dispatch.py verify_tag_target_access + BulkVmExecutor snapshot branch
    tag_projects: Any = SimpleNamespace(
        require_resource_permission=AsyncMock(),
        require_capability=AsyncMock(),
    )
    tags_repo: Any = SimpleNamespace(find_vapp=AsyncMock(return_value=None))
    admin_p = _principal(admin=True)
    user_p = _principal(admin=False)
    await verify_tag_target_access(
        tags_repo, ResourceRef(project_id, "disk", uuid4()), principal=user_p, projects=tag_projects
    )
    with pytest.raises(InvalidRequestError):
        await verify_tag_target_access(
            tags_repo, ResourceRef(project_id, "vapp", uuid4()), principal=user_p, projects=tag_projects
        )
    tags_repo.find_vapp = AsyncMock(return_value=SimpleNamespace())
    await verify_tag_target_access(
        tags_repo, ResourceRef(project_id, "vapp", uuid4()), principal=user_p, projects=tag_projects
    )
    with pytest.raises(NotAuthorizedError):
        await verify_tag_target_access(
            tags_repo, ResourceRef(project_id, "node", uuid4()), principal=user_p, projects=tag_projects
        )
    assert (
        await verify_tag_target_access(
            tags_repo, ResourceRef(project_id, "node", uuid4()), principal=admin_p, projects=tag_projects
        )
        is None
    )

    bulk_exec = BulkVmExecutor(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock())
    bulk_exec.snapshots = SimpleNamespace(  # type: ignore[assignment]
        create=AsyncMock(return_value=TaskAccepted(task_id=uuid4(), vm_id=vm_id, task_url="/s", replayed=False))
    )
    snap_item: Any = SimpleNamespace(
        vm=vm,
        operation="snapshot",
        delay_seconds=0,
        key="k-snap",
        snapshot_description="desc",
        observed_state="running",
    )
    await bulk_exec._dispatch(
        project_id,
        snap_item,
        SimpleNamespace(  # type: ignore[arg-type]
            audit=SimpleNamespace(actor="a", request_id="r"),
            reason="why",
            snapshot_prefix="p",
            now=datetime.now(UTC),
        ),
    )

    # 7. CatalogSyncAndImport error branches
    cat_svc = CatalogSyncAndImport(
        MagicMock(),
        StorageRuntime(clock=lambda: datetime.now(UTC), store=None, agents=MagicMock()),
        MagicMock(),
    )
    with pytest.raises(ContentLibrarySyncError):
        bad_lib: Any = SimpleNamespace(library_type="local", subscription_url=None)
        await cat_svc._resolve_feed_items(bad_lib, None)
    with pytest.raises(ContentLibrarySyncError):
        await cat_svc._import_as_iso(
            SimpleNamespace(id=uuid4(), project_id=project_id),  # type: ignore[arg-type]
            SimpleNamespace(id=uuid4()),  # type: ignore[arg-type]
            SimpleNamespace(name="x.iso", download=True, destination=None),  # type: ignore[arg-type]
            SimpleNamespace(actor="a", owner_user_id=uuid4()),  # type: ignore[arg-type]
        )

    # 8. HypervisorEventWatcher cursor & refresh batch branches
    db = Database(database_url)
    try:
        bus = LiveEventBus()
        refresher: Any = SimpleNamespace(poll_node=AsyncMock(return_value=True))

        @asynccontextmanager
        async def _fake_stream(
            _endpoint: str, *, _pin: bytes, _after_seq: int = 0
        ) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
            async def _gen() -> AsyncIterator[HypervisorEvent]:
                yield HypervisorEvent(
                    seq=7, source="domain", kind="lifecycle", lifecycle="started", occurred_at_unix_ms=1
                )

            yield _gen()

        watcher = HypervisorEventWatcher(
            db,
            SimpleNamespace(stream_events=_fake_stream),
            bus,
            EventWatcherOptions(refresher=refresher, sync_interval=0.05, refresh_debounce_seconds=0.01),
        )

        async def _one_event() -> AsyncIterator[HypervisorEvent]:
            yield HypervisorEvent(seq=7, source="domain", kind="lifecycle", lifecycle="started", occurred_at_unix_ms=1)

        await watcher._consume_node_events(node_id, node.cluster_id, _one_event())
        assert watcher._cursors[node_id] == 7
        await asyncio.sleep(0.05)
        refresher.poll_node.assert_awaited()

        notice = LiveEventNotice(
            seq=1,
            occurred_at_unix_ms=1,
            source="domain",
            kind="lifecycle",
            lifecycle="started",
            detail=None,
            node_id=node_id,
            cluster_id=node.cluster_id,
            project_id=None,
            vm_id=None,
            domain_uuid=None,
            domain_name=None,
        )
        await watcher._refresh_batch(node_id, [notice])
        watcher._refresher = None
        await watcher._refresh_batch(node_id, [notice])
        await watcher.stop()
    finally:
        await db.dispose()
