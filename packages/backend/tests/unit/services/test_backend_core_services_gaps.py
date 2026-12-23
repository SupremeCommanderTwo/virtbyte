"""
Unit tests closing coverage gaps in core backend services: provisioning, dispatch,
projects, identity users, storage ops, online ops and resilience.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.errors import (
    DiskMoveError,
    DiskNotFoundError,
    HostPoolNotFoundError,
    IdentityError,
    InvalidCredentialsError,
    InvalidRequestError,
    IsoNotFoundError,
    IsoStateError,
    NodeNotFoundError,
    NodeUnavailableError,
    NotAuthorizedError,
    NotManagedError,
    PlacementRefusedError,
    ProjectExistsError,
    ProjectForbiddenError,
    StoragePolicyMismatchError,
    StoragePolicyNotFoundError,
    UserConflictError,
    UserNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    Cluster,
    ClusterResiliencePolicy,
    CustomRole,
    DpmRecommendation,
    DrsRecommendation,
    IdentityUser,
    ImageVersion,
    IsoImage,
    ManagedStoragePool,
    ManagedVm,
    Network,
    Node,
    Project,
    StoragePolicy,
    StoragePool,
    Vapp,
    VirtualDisk,
)
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.sessions import SessionRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.identity import (
    ProjectRoleView,
    UserCreateRequest,
    UserProfileUpdate,
)
from virtbyte_backend.schemas.online_ops import DiskResizeRequest, HotPlugDiskAttachRequest
from virtbyte_backend.schemas.proactive_dpm import ProactiveHealthSignalRequest
from virtbyte_backend.schemas.projects import ProjectCreate, ProjectMemberUpdate
from virtbyte_backend.schemas.resilience import (
    AffinityRuleCreate,
    HaFailoverTriggerRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.identity.users import UserManagementCoordinator
from virtbyte_backend.services.online_ops.disk_clone import DiskAndCloneCoordinator
from virtbyte_backend.services.online_ops.hot_plug import HotPlugCoordinator
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.provisioning.disks import ProvisioningDisks
from virtbyte_backend.services.provisioning.placement import PlacementPolicy, ProvisioningPlacement
from virtbyte_backend.services.resilience.ha_drs import HaDrsCoordinator
from virtbyte_backend.services.resilience.migration import _resolve_target_uri
from virtbyte_backend.services.resilience.policies_pools import ResiliencePolicyCoordinator
from virtbyte_backend.services.resilience.proactive_dpm import ProactiveDpmService
from virtbyte_backend.services.storage_ops.disk_move import DiskMoveCoordinator
from virtbyte_backend.services.storage_ops.shared_pools import (
    delete_shared_cluster_pool,
    reconcile_cluster_pools,
)
from virtbyte_backend.services.vm_dispatch import verify_tag_target_access


async def _seed_node_pool_project(
    session: object, tmp_path: Path
) -> tuple[Node, StoragePool, Network, Project, Cluster]:
    now = datetime.now(UTC)
    cluster = Cluster(id=uuid4(), name=f"c-{uuid4().hex[:6]}")
    node = Node(
        id=uuid4(),
        name=f"h-{uuid4().hex[:6]}",
        cluster_id=cluster.id,
        endpoint="https://10.0.0.1:8443",
        certificate_sha256=b"\x01" * 32,
        capabilities=["compute", "storage_admin", "live_migration"],
        last_seen_at=now,
    )
    pool = StoragePool(
        id=uuid4(),
        node_id=node.id,
        pool_uuid=uuid4(),
        name="images",
        type="dir",
        state="running",
        capacity_bytes=500 << 30,
        allocation_bytes=100 << 30,
        available_bytes=200 << 30,
        target_path=str(tmp_path),
        first_seen_at=now,
    )
    net = Network(
        id=uuid4(),
        node_id=node.id,
        network_uuid=uuid4(),
        name="default",
        active=True,
        bridge="virbr0",
        forward_mode="nat",
        first_seen_at=now,
    )
    project = Project(id=uuid4(), name=f"p-{uuid4().hex[:6]}")
    session.add(cluster)  # type: ignore[attr-defined]
    session.add(project)  # type: ignore[attr-defined]
    await session.flush()  # type: ignore[attr-defined]
    session.add(node)  # type: ignore[attr-defined]
    await session.flush()  # type: ignore[attr-defined]
    session.add_all([pool, net])  # type: ignore[attr-defined]
    await session.flush()  # type: ignore[attr-defined]
    return node, pool, net, project, cluster


async def test_users_projects_and_dispatch_gaps(database_url: str) -> None:
    db = Database(database_url)
    try:
        async with db.transaction() as session:
            project = Project(id=uuid4(), name="proj-a")
            user1 = IdentityUser(id=uuid4(), issuer="local", subject="local:u1", username="alice", display_name="Alice")
            user2 = IdentityUser(id=uuid4(), issuer="local", subject="local:u2", username="bob", display_name="Bob")
            role = CustomRole(id=uuid4(), name=f"Viewer-{uuid4().hex[:6]}", description="v", permissions=["vm.view"])
            session.add_all([project, user1, user2, role])
            await session.flush()

            svc = UserManagementCoordinator(
                session, UserRepository(session), SessionRepository(session), AuditRepository(session)
            )
            loopback = Principal(user_id=None, display_name="Local", platform_admin=True)
            assert (await svc.get_profile(loopback)).username == "local-operator"
            assert (await svc.update_self_locale(None, "ru", actor="local")).locale == "ru"
            with pytest.raises(InvalidRequestError):
                await svc.update_self_profile(None, UserProfileUpdate(display_name="X"), actor="local")
            with pytest.raises(UserNotFoundError):
                await svc.update_self_profile(uuid4(), UserProfileUpdate(display_name="X"), actor="local")
            with pytest.raises(UserNotFoundError):
                await svc.update_self_locale(uuid4(), "en", actor="local")

            await svc.update_self_profile(
                user1.id, UserProfileUpdate(display_name="Alice 2", new_password="new-password-123"), actor="alice"
            )
            with pytest.raises(InvalidCredentialsError):
                await svc.update_self_profile(
                    user1.id,
                    UserProfileUpdate(
                        display_name="Alice 2", current_password="wrong", new_password="another-password-123"
                    ),
                    actor="alice",
                )

            with pytest.raises(UserConflictError):
                await svc.create_local_user(
                    UserCreateRequest(username="alice", display_name="Dup", password="password-123456"), actor="admin"
                )

            with pytest.raises(InvalidRequestError):
                await svc.delete_user(user1.id, acting_user_id=user1.id, actor="alice")
            with pytest.raises(UserNotFoundError):
                await svc.delete_user(uuid4(), acting_user_id=user1.id, actor="alice")
            with pytest.raises(IdentityError):
                await svc.set_user(uuid4(), platform_admin=True, disabled=False, actor="admin")
            with pytest.raises(InvalidRequestError):
                await svc.set_member(
                    user1.id, project.id, MembershipAssignment(role.id, "all", ["bad.perm"]), actor="admin"
                )
            with pytest.raises(InvalidRequestError):
                await svc._validate_role_entries(
                    [ProjectRoleView(project_id=project.id, project_name="proj-a", role_id=None, permissions=[])]
                )
            with pytest.raises(InvalidRequestError):
                await svc._validate_role_ids([uuid4()])
            await svc.apply_role(user2.id, project.id, MembershipAssignment(None, "all", []))

            # ProjectService branches
            psvc = ProjectService(session)
            member_p = Principal(
                user_id=user2.id,
                display_name="Bob",
                platform_admin=False,
                permissions={project.id: frozenset(["vm.view"])},
            )
            with pytest.raises(ProjectForbiddenError):
                await psvc.require_acl_manager(member_p, project.id, "vm", uuid4())
            admin_p = Principal(user_id=None, display_name="Admin", platform_admin=True)
            with pytest.raises(ProjectExistsError):
                async with session.begin_nested():
                    await psvc.create(admin_p, ProjectCreate(name="proj-a"))

            await psvc.update_member(
                admin_p,
                project.id,
                user2.id,
                ProjectMemberUpdate(role_id=role.id, scope="own", permissions=["vm.operate"]),
            )
            assert len(await psvc.list_members(admin_p, project.id)) >= 1
            await psvc.remove_member(admin_p, project.id, user2.id)

            # authorize_tagging_target for vapp & non-admin global resource
            vapp = Vapp(id=uuid4(), project_id=project.id, name="stack1")
            session.add(vapp)
            await session.flush()
            tags_repo = AsyncMock()
            tags_repo.find_vapp.return_value = None
            with pytest.raises(InvalidRequestError):
                await verify_tag_target_access(
                    tags_repo,
                    SimpleNamespace(kind="vapp", project_id=project.id, id=vapp.id),  # type: ignore[arg-type]
                    principal=admin_p,
                    projects=psvc,
                )
                with pytest.raises(NotAuthorizedError):
                    await verify_tag_target_access(
                        tags_repo,
                        SimpleNamespace(kind="cluster", project_id=None, id=uuid4()),  # type: ignore[arg-type]
                        principal=member_p,
                        projects=psvc,
                    )
    finally:
        await db.dispose()


async def test_placement_disks_and_storage_move_shared_pools_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime.now(UTC)

    try:
        async with db.transaction() as session:
            node, pool, net, project, cluster = await _seed_node_pool_project(session, tmp_path)
            iso = IsoImage(
                id=uuid4(),
                project_id=project.id,
                name="debian.iso",
                state="UPLOADING",
                sha256="a" * 64,
                size_bytes=1024,
            )
            policy = StoragePolicy(id=uuid4(), name="pol-nfs", pool_types=["netfs"])
            img = ImageVersion(
                id=uuid4(),
                project_id=project.id,
                name="u24",
                source_sha256="b" * 64,
                source_bytes=1024,
                state="READY",
                source_format="qcow2",
                artifact_path="/var/lib/virtbyte/img.qcow2",
                sha256="b" * 64,
                file_bytes=1024,
                virtual_bytes=50 << 30,
            )
            session.add_all([iso, policy, img])
            await session.flush()

            freshness = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
            admission = Admission(session, freshness, lambda: now)
            planner = ProvisioningPlacement(session, admission, PlacementPolicy(freshness, True), lambda: now)
            with pytest.raises(IsoNotFoundError):
                await planner._iso(project.id, uuid4())
            with pytest.raises(IsoStateError):
                await planner._iso(project.id, iso.id)
            with pytest.raises(StoragePolicyNotFoundError):
                await planner._storage_policy(uuid4())
            with pytest.raises(StoragePolicyMismatchError):
                planner._filter_candidates_for_policy([(node, pool, net)], policy)

            dsvc = ProvisioningDisks(StorageRepository(session))
            with pytest.raises(DiskNotFoundError):
                await dsvc.get_disk(project.id, uuid4())

            origin_vm = ManagedVm(
                id=uuid4(),
                project_id=project.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="origin",
                vcpus=1,
                memory_bytes=512 << 20,
                deleted_at=None,
            )
            pool2 = StoragePool(
                id=uuid4(),
                node_id=node.id,
                pool_uuid=uuid4(),
                name="fast",
                type="dir",
                state="inactive",
                capacity_bytes=100 << 30,
                allocation_bytes=0,
                available_bytes=10 << 30,
                target_path=str(tmp_path),
                first_seen_at=now,
            )
            node2 = Node(
                id=uuid4(),
                name="h2",
                cluster_id=cluster.id,
                endpoint="https://10.0.0.2:8443",
                certificate_sha256=b"\x02" * 32,
                capabilities=[],
                last_seen_at=now,
            )
            session.add_all([origin_vm, pool2, node2])
            await session.flush()
            d1 = VirtualDisk(
                id=uuid4(),
                project_id=project.id,
                vm_id=origin_vm.id,
                origin_vm_id=origin_vm.id,
                pool_id=pool.id,
                role="root",
                slot=0,
                volume_name=f"virtbyte-{origin_vm.id}-root.qcow2",
                capacity_bytes=20 << 30,
                state="READY",
            )
            d2 = VirtualDisk(
                id=uuid4(),
                project_id=project.id,
                vm_id=origin_vm.id,
                origin_vm_id=origin_vm.id,
                pool_id=pool2.id,
                role="data",
                slot=1,
                volume_name=f"virtbyte-{origin_vm.id}-data1.qcow2",
                capacity_bytes=20 << 30,
                state="RETAINED",
            )
            session.add_all([d1, d2])
            await session.flush()

            assert await dsvc.lock_and_validate_attachable_disks(project.id, []) == []
            with pytest.raises(PlacementRefusedError):
                await dsvc.lock_and_validate_attachable_disks(project.id, [uuid4()])
            with pytest.raises(PlacementRefusedError):
                await dsvc.lock_and_validate_attachable_disks(project.id, [d1.id, d2.id])
            with pytest.raises(PlacementRefusedError):
                await dsvc.lock_and_validate_attachable_disks(project.id, [d1.id])
            with pytest.raises(PlacementRefusedError):
                await dsvc.lock_and_validate_attachable_disks(project.id, [d2.id])

            # DiskMoveCoordinator validations
            dm = DiskMoveCoordinator(session, admission, MagicMock(), MagicMock())
            with pytest.raises(DiskNotFoundError):
                await dm._lock_movable_disk(project.id, origin_vm, uuid4(), pool.id)
            with pytest.raises(DiskMoveError, match="already resides"):
                await dm._lock_movable_disk(project.id, origin_vm, d1.id, pool.id)
            with pytest.raises(HostPoolNotFoundError):
                await dm._validate_move_pools(origin_vm, d1, uuid4())
            with pytest.raises(DiskMoveError, match="not an active"):
                await dm._validate_move_pools(origin_vm, d1, pool2.id)
            pool2.state = "running"
            with pytest.raises(DiskMoveError, match="insufficient free"):
                await dm._validate_move_pools(origin_vm, d1, pool2.id)
            pool2.available_bytes = 100 << 30
            origin_vm.storage_policy_id = policy.id
            with pytest.raises(StoragePolicyMismatchError):
                await dm._validate_move_pools(origin_vm, d1, pool2.id)

            # Shared pool helpers
            agent_port = AsyncMock()
            agent_port.delete_storage_pool.side_effect = AgentError("boom")
            ops_repo = MagicMock()
            msp = ManagedStoragePool(
                node_id=node.id,
                cluster_id=cluster.id,
                libvirt_uuid=uuid4(),
                name="shared-nfs",
                pool_type="netfs",
                shared_key="nfs://10.0.0.5/exp",
                target_path="/mnt/nfs",
            )
            ops_repo.list_managed_by_shared_key = AsyncMock(return_value=[msp])
            with pytest.raises(NodeUnavailableError):
                await delete_shared_cluster_pool(ops_repo, agent_port, {node.id: node}, msp)
            ops_repo.list_cluster_shared_pools = AsyncMock(return_value=[])
            assert await reconcile_cluster_pools(ops_repo, agent_port, cluster.id, lambda: now) == []
    finally:
        await db.dispose()


async def test_online_ops_and_resilience_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime.now(UTC)

    try:
        async with db.transaction() as session:
            node, pool, _net, project, cluster = await _seed_node_pool_project(session, tmp_path)
            node2 = Node(
                id=uuid4(),
                name="h2",
                cluster_id=cluster.id,
                endpoint="https://10.0.0.2:8443",
                certificate_sha256=b"\x02" * 32,
                capabilities=["compute", "storage_admin", "live_migration"],
                last_seen_at=now,
            )
            vm = ManagedVm(
                id=uuid4(),
                project_id=project.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="vm1",
                vcpus=2,
                memory_bytes=2 << 30,
                desired_power="running",
                generation=1,
            )
            session.add(node2)
            await session.flush()
            session.add(vm)
            await session.flush()

            freshness = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
            admission = Admission(session, freshness, lambda: now)
            vms_repo = ManagedVmRepository(session)
            storage_repo = StorageRepository(session)
            hp = HotPlugCoordinator(admission, MagicMock(), vms_repo, storage_repo)
            ctx = OperationContext(actor="a", request_id="r1", key="k1")
            with pytest.raises(NotManagedError):
                await hp._prepare_attach_disk(vm, HotPlugDiskAttachRequest(expected_generation=1, size_gib=5), slot=1)

            root = VirtualDisk(
                id=uuid4(),
                project_id=project.id,
                vm_id=vm.id,
                origin_vm_id=vm.id,
                pool_id=pool.id,
                role="root",
                slot=0,
                volume_name=f"virtbyte-{vm.id}-root.qcow2",
                capacity_bytes=20 << 30,
                state="READY",
            )
            session.add(root)
            await session.flush()

            dc = DiskAndCloneCoordinator(admission, MagicMock(), vms_repo, storage_repo)
            with pytest.raises(DiskNotFoundError):
                await dc._resize_spec(
                    vm, DiskResizeRequest(disk_id=uuid4(), new_capacity_gib=30, expected_generation=1)
                )
            with pytest.raises(InvalidRequestError):
                await dc._resize_spec(
                    vm, DiskResizeRequest(disk_id=root.id, new_capacity_gib=10, expected_generation=1)
                )

            # ResilienceRepository helpers
            rrepo = ResilienceRepository(session)
            assert await rrepo.cluster_vms([]) == []
            assert await rrepo.vm_disk_pool_uuids(uuid4(), node2.id) == ([], True)
            req_uuids, shared = await rrepo.vm_disk_pool_uuids(vm.id, node2.id)
            assert req_uuids == [pool.pool_uuid] and shared is False

            assert (
                _resolve_target_uri("qemu+tls://node2/system", "https://h2:8443", encrypted=True)
                == "qemu+tls://node2/system"
            )
            assert (
                _resolve_target_uri("qemu:///system", "https://h2.internal:8443", encrypted=False)
                == "qemu+tcp://h2.internal/system"
            )

            # ProactiveDpmService error & apply paths
            audit = AuditContext(actor="admin", request_id="r2")
            dpm = ProactiveDpmService(session, freshness, lambda: now)
            dpm_policy = ClusterResiliencePolicy(
                cluster_id=cluster.id,
                proactive_ha_enabled=True,
                proactive_ha_mode="evacuate",
                dpm_enabled=True,
            )
            rec_standby = DpmRecommendation(
                id=uuid4(),
                cluster_id=cluster.id,
                node_id=node.id,
                action="enter_standby",
                reason="low load",
                cluster_load_percent=10,
                status="PENDING",
            )
            rec_wake = DpmRecommendation(
                id=uuid4(),
                cluster_id=cluster.id,
                node_id=node2.id,
                action="wake_host",
                reason="high load",
                cluster_load_percent=85,
                status="PENDING",
            )
            session.add_all([dpm_policy, rec_standby, rec_wake])
            await session.flush()

            hl_mock = AsyncMock()
            hl_mock.evacuate.return_value = SimpleNamespace(drained_vms=[])
            sig = await dpm.report_health_signal(
                cluster.id,
                ProactiveHealthSignalRequest(
                    node_id=node.id,
                    signal_source="manual",
                    severity="critical",
                    summary="fan failed",
                ),
                lifecycle=hl_mock,
                audit=audit,
            )
            assert sig.node_name == node.name
            with pytest.raises(InvalidRequestError):
                await dpm.apply_recommendation(cluster.id, uuid4(), lifecycle=hl_mock, audit=audit)
            res_sb = await dpm.apply_recommendation(cluster.id, rec_standby.id, lifecycle=hl_mock, audit=audit)
            assert res_sb.status == "APPLIED"
            node2.maintenance = True
            node2.maintenance_reason = "standby"
            res_wk = await dpm.apply_recommendation(cluster.id, rec_wake.id, lifecycle=hl_mock, audit=audit)
            assert res_wk.status == "APPLIED"

            # ResiliencePolicyCoordinator error paths
            cp = ResiliencePolicyCoordinator(session, lambda: now)
            with pytest.raises(InvalidRequestError):
                await cp.delete_resource_pool(cluster.id, uuid4())
            with pytest.raises(InvalidRequestError):
                await cp.create_affinity_rule(
                    cluster.id,
                    AffinityRuleCreate(name="r1", rule_type="vm_to_host_must", vm_ids=[vm.id], node_ids=[]),
                    audit=audit,
                )
            with pytest.raises(InvalidRequestError):
                await cp.delete_affinity_rule(cluster.id, uuid4())

            # HaDrsCoordinator error & apply/dismiss paths
            hadrs = HaDrsCoordinator(session, admission, None, lambda: now)
            with pytest.raises(NodeNotFoundError):
                await hadrs.trigger_ha_failover(
                    cluster.id, HaFailoverTriggerRequest(failed_node_id=uuid4(), reason="dead"), audit=audit
                )
            drs_rec = DrsRecommendation(
                id=uuid4(),
                cluster_id=cluster.id,
                vm_id=vm.id,
                source_node_id=node.id,
                target_node_id=node2.id,
                reason="balance",
                status="proposed",
                imbalance_before=30,
                imbalance_after=10,
            )
            session.add(drs_rec)
            await session.flush()
            assert (await hadrs.dismiss_drs_recommendation(cluster.id, drs_rec.id)).status == "dismissed"
            with pytest.raises(InvalidRequestError):
                await hadrs.apply_drs_recommendation(cluster.id, drs_rec.id, context=ctx)
            with pytest.raises(InvalidRequestError):
                await hadrs.dismiss_drs_recommendation(cluster.id, uuid4())
            await hadrs.apply_all_drs_recommendations(cluster.id, context=ctx)
    finally:
        await db.dispose()
