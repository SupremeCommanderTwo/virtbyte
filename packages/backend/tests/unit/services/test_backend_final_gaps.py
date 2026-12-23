"""
Unit tests closing final backend coverage gaps in reconciliation, host lifecycle,
scheduler, monitoring, layout, sign-in, task execution and event watcher.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.reconciliation import DriftKind, ReconcileAssessment, RepairAction
from virtbyte_backend.errors import (
    InvalidRequestError,
    NodeNotFoundError,
    NodeUnavailableError,
    NotAuthorizedError,
    NotManagedError,
    PlacementRefusedError,
    ProjectNotFoundError,
    SignInFailedError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    Cluster,
    IdentityUser,
    IsoImage,
    ManagedVm,
    Network,
    Node,
    Project,
    RetainedDiskFence,
    ScheduledTask,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.schemas.operations_ha import AlarmRuleCreate
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.host_lifecycle import HostLifecycleService
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.management.layout import DiskLayout, ManagementLayout
from virtbyte_backend.services.operations_ha.monitoring import MonitoringService
from virtbyte_backend.services.operations_ha.scheduler import ScheduleDispatchers, dispatch_due_schedule
from virtbyte_backend.services.reconciliation import ReconciliationService
from virtbyte_backend.services.sign_in import SignInOptions, SignInService
from virtbyte_backend.workers.event_watcher import DomainRefresher, EventWatcherOptions, HypervisorEventWatcher
from virtbyte_backend.workers.tasks.execution import Execution, ExecutionOptions, RetryReason
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.agent import CAPABILITY_HOST_LIFECYCLE
from virtbyte_contracts.commands import HardwareProfile


async def test_reconcile_host_lifecycle_layout_and_scheduler_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    freshness = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))

    try:
        async with db.transaction() as session:
            cluster = Cluster(id=uuid4(), name="c-fin")
            project = Project(id=uuid4(), name="p-fin")
            node = Node(
                id=uuid4(),
                cluster_id=cluster.id,
                name="n-fin",
                endpoint="https://10.0.0.10:8443",
                certificate_sha256=b"\x0a" * 32,
                capabilities=["compute", "vm_actions", "configure", "cleanup", CAPABILITY_HOST_LIFECYCLE],
                last_seen_at=now,
            )
            pool = StoragePool(
                id=uuid4(),
                node_id=node.id,
                pool_uuid=uuid4(),
                name="p1",
                type="dir",
                state="running",
                capacity_bytes=500 << 30,
                allocation_bytes=0,
                available_bytes=200 << 30,
                target_path=str(tmp_path),
                first_seen_at=now,
            )
            pool2 = StoragePool(
                id=uuid4(),
                node_id=node.id,
                pool_uuid=uuid4(),
                name="p2",
                type="dir",
                state="running",
                capacity_bytes=500 << 30,
                allocation_bytes=0,
                available_bytes=200 << 30,
                target_path=str(tmp_path),
                first_seen_at=now,
            )
            net = Network(
                id=uuid4(),
                node_id=node.id,
                network_uuid=uuid4(),
                name="net0",
                active=True,
                bridge="br0",
                forward_mode="nat",
                first_seen_at=now,
            )
            user = IdentityUser(id=uuid4(), issuer="local", subject="local:fin", username="fin", display_name="Fin")
            session.add_all([cluster, project, user])
            await session.flush()
            session.add(node)
            await session.flush()
            session.add_all([pool, pool2, net])
            await session.flush()

            vm = ManagedVm(
                id=uuid4(),
                project_id=project.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="vm-fin",
                vcpus=2,
                memory_bytes=1 << 30,
                desired_power="running",
                generation=1,
            )
            iso_unready = IsoImage(
                id=uuid4(),
                project_id=project.id,
                name="r.iso",
                sha256="1" * 64,
                size_bytes=512,
                state="UPLOADING",
            )
            session.add_all([vm, iso_unready])
            await session.flush()
            vm.iso_image_id = iso_unready.id

            root = VirtualDisk(
                id=uuid4(),
                project_id=project.id,
                vm_id=vm.id,
                origin_vm_id=vm.id,
                pool_id=pool.id,
                role="root",
                slot=0,
                volume_name=f"virtbyte-{vm.id}-root.qcow2",
                capacity_bytes=10 << 30,
                state="READY",
            )
            data_other = VirtualDisk(
                id=uuid4(),
                project_id=project.id,
                vm_id=vm.id,
                origin_vm_id=vm.id,
                pool_id=pool2.id,
                role="data",
                slot=1,
                volume_name=f"virtbyte-{vm.id}-data1.qcow2",
                capacity_bytes=10 << 30,
                state="READY",
            )
            session.add_all([root, data_other])
            await session.flush()

            # ManagementLayout gaps
            admission = Admission(session, freshness, lambda: now)
            layout = ManagementLayout(session, admission, MagicMock())
            owned_map = await layout.owned_disk_pools(vm)
            assert owned_map[data_other.volume_name] == pool2.pool_uuid
            assert await layout.iso_source(vm) is None
            with pytest.raises(NodeUnavailableError):
                await layout.resolve_configure_attachments(
                    vm,
                    node,
                    await layout.disk_layout(vm),
                    Configuration(vcpus=2, memory_mib=1024, hardware=HardwareProfile(), attached_disk_ids=[uuid4()]),
                )
            with pytest.raises(NotManagedError):
                await layout.resolve_extra_nics(
                    vm,
                    Configuration(
                        vcpus=2,
                        memory_mib=1024,
                        hardware=HardwareProfile(extra_nics=[{"model": "virtio"}]),
                    ),
                )
            fence = RetainedDiskFence(source_vm_id=vm.id, project_id=project.id, fenced_by_vm_id=vm.id, disk_id=root.id)
            session.add(fence)
            await session.flush()
            with pytest.raises(PlacementRefusedError):
                await layout.require_not_fenced(vm)

            # ReconciliationService gaps
            mgmt_mock = MagicMock()
            mgmt_mock.disk_layout = AsyncMock(return_value=DiskLayout(pool, 0, False, []))
            rec = ReconciliationService(session, admission, mgmt_mock, freshness, lambda: now)
            plan_start = ReconcileAssessment(
                drift_kind=DriftKind.POWER_MISMATCH,
                repair_action=RepairAction.START,
                reason="stopped",
                safe_to_auto_repair=True,
            )
            await rec._try_auto_repair(vm, node, plan_start, now)
            plan_redef = ReconcileAssessment(
                drift_kind=DriftKind.MISSING_DOMAIN,
                repair_action=RepairAction.REDEFINE,
                reason="cfg",
                safe_to_auto_repair=True,
            )
            await rec._try_auto_repair(vm, node, plan_redef, now)
            plan_clean = ReconcileAssessment(
                drift_kind=DriftKind.UNEXPECTED_DOMAIN,
                repair_action=RepairAction.CLEANUP,
                reason="cleanup",
                safe_to_auto_repair=True,
            )
            await rec._try_auto_repair(vm, node, plan_clean, now)

            # HostLifecycleService gaps
            agent = AsyncMock()
            agent.get_host_patches.side_effect = AgentError("patch err")
            hl = HostLifecycleService(session, admission, MagicMock(), agent, lambda: now)
            audit = AuditContext(actor="admin", request_id="req1")
            with pytest.raises(NodeUnavailableError):
                await hl.check_patches(node.id, audit=audit)
            with pytest.raises(NodeNotFoundError):
                await hl.list_patch_runs(uuid4())
            node.revoked = True
            with pytest.raises(NodeUnavailableError):
                await hl._require_capable(node.id)

            # MonitoringService gaps
            mon = MonitoringService(session, lambda: now)
            user_p = Principal(user_id=user.id, display_name="Fin", platform_admin=False, permissions={})
            with pytest.raises(InvalidRequestError):
                await mon.require_metric_access(user_p, "cluster", cluster.id)
            with pytest.raises(NotAuthorizedError):
                await mon.require_metric_access(user_p, "vm", vm.id)
            with pytest.raises(InvalidRequestError):
                await mon.create_alarm_rule(
                    AlarmRuleCreate(
                        name="a1",
                        target_kind="vm",
                        target_id=vm.id,
                        metric="cpu_percent",
                        operator="gt",
                        threshold=90.0,
                        webhook_url="ftp://bad",
                    )
                )
            with pytest.raises(ProjectNotFoundError):
                await mon.create_alarm_rule(
                    AlarmRuleCreate(
                        project_id=uuid4(),
                        name="a1",
                        target_kind="vm",
                        target_id=vm.id,
                        metric="cpu_percent",
                        operator="gt",
                        threshold=90.0,
                    )
                )
            with pytest.raises(InvalidRequestError):
                await mon.test_alarm_rule(uuid4())
            with pytest.raises(InvalidRequestError):
                await mon.delete_alarm_rule(uuid4())

            # Automation scheduler gaps
            metering = MagicMock()
            metering.sample_usage = AsyncMock(side_effect=VirtbyteError("fail"))
            power = MagicMock()
            power.request_action = AsyncMock(return_value=None)
            snaps = MagicMock()
            snaps.create = AsyncMock(return_value=None)
            baks = MagicMock()
            baks.create = AsyncMock(return_value=None)
            dispatchers = ScheduleDispatchers(power=power, snapshots=snaps, backups=baks, metering=metering)
            vms_repo = ManagedVmRepository(session)
            s_sample = ScheduledTask(
                project_id=project.id,
                name="m",
                action="sample_usage",
                cron_expr="0 * * * *",
                next_run_at=now,
                created_at=now,
            )
            assert (
                await dispatch_due_schedule(s_sample, vms_repo, dispatchers=dispatchers, now=now)
                == "SKIPPED:metering-error"
            )
            s_none = ScheduledTask(
                project_id=project.id,
                name="n",
                action="start",
                cron_expr="0 * * * *",
                vm_id=None,
                next_run_at=now,
                created_at=now,
            )
            assert await dispatch_due_schedule(s_none, vms_repo, dispatchers=dispatchers, now=now) == "TRIGGERED"
            s_miss = ScheduledTask(
                project_id=project.id,
                name="x",
                action="start",
                cron_expr="0 * * * *",
                vm_id=uuid4(),
                next_run_at=now,
                created_at=now,
            )
            assert (
                await dispatch_due_schedule(s_miss, vms_repo, dispatchers=dispatchers, now=now) == "SKIPPED:missing-vm"
            )
            s_start = ScheduledTask(
                project_id=project.id,
                name="st",
                action="start",
                cron_expr="0 * * * *",
                vm_id=vm.id,
                next_run_at=now,
                created_at=now,
            )
            assert await dispatch_due_schedule(s_start, vms_repo, dispatchers=dispatchers, now=now) == "DISPATCHED"
            s_snap = ScheduledTask(
                project_id=project.id,
                name="sn",
                action="snapshot",
                cron_expr="0 * * * *",
                vm_id=vm.id,
                next_run_at=now,
                created_at=now,
            )
            assert await dispatch_due_schedule(s_snap, vms_repo, dispatchers=dispatchers, now=now) == "DISPATCHED"
            s_bak = ScheduledTask(
                project_id=project.id,
                name="bk",
                action="backup",
                cron_expr="0 * * * *",
                vm_id=vm.id,
                next_run_at=now,
                created_at=now,
            )
            assert await dispatch_due_schedule(s_bak, vms_repo, dispatchers=dispatchers, now=now) == "DISPATCHED"

            # SignInService error paths
            si = SignInService(MagicMock(), SignInOptions(oidc=None), lambda: now, session=session)
            with pytest.raises(SignInFailedError):
                await si.finish(code="", state="s", browser_token="t")
            with pytest.raises(SignInFailedError):
                await si.finish(code="c", state="", browser_token="t")
            with pytest.raises(SignInFailedError):
                await si.finish(code="c", state="s", browser_token=None)
            with pytest.raises(SignInFailedError):
                await si._resolve_provider(None, error_cls=SignInFailedError)
            with pytest.raises(SignInFailedError):
                await si._resolve_provider(uuid4(), error_cls=SignInFailedError)
    finally:
        await db.dispose()


async def test_execution_and_event_watcher_gaps(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    bus = LiveEventBus()

    try:
        # Execution retry & deadline hold paths
        exe = Execution(db, ExecutionOptions(clock=lambda: now, jitter=lambda: 1.0, live_events=bus))
        delivery = SimpleNamespace(
            task_id=uuid4(),
            claim_epoch=1,
            cluster_id=uuid4(),
            request=SimpleNamespace(
                node_id=uuid4(), project_id=uuid4(), vm_id=uuid4(), deadline_unix_ms=1000, command_id=uuid4()
            ),
        )
        exe.publish(delivery, "running", "RUNNING")  # type: ignore[arg-type]
        await exe.progress(delivery, "stage1")  # type: ignore[arg-type]
        await exe.complete(delivery, None, "err")  # type: ignore[arg-type]

        # _retry_later wait_stage & deadline passed
        tasks_repo = MagicMock()
        task = SimpleNamespace(
            id=uuid4(),
            node_id=uuid4(),
            project_id=uuid4(),
            vm_id=uuid4(),
            status="RUNNING",
            last_error=None,
            lease_until=now,
            updated_at=now,
            deadline=now - timedelta(seconds=1),
            attempts=1,
            stage="",
            next_attempt_at=now,
        )
        exe._retry_later(tasks_repo, task, now, RetryReason("waiting", stage="agent-busy"))  # type: ignore[arg-type]
        assert tasks_repo.mock_calls

        # HypervisorEventWatcher _refresh_batch poll_domain -> poll_node fallback + reconcile_streams
        agents = MagicMock()

        class _Refresher(DomainRefresher):
            async def poll_domain(self, node_id: UUID, domain_uuid: UUID) -> bool:
                _ = (node_id, domain_uuid)
                return False

            async def poll_node(self, node_id: UUID) -> bool:
                _ = node_id
                self.node_polls += 1
                return True

            node_polls = 0

        refresher = _Refresher()
        watcher = HypervisorEventWatcher(
            db,
            agents,
            bus,
            options=EventWatcherOptions(refresher=refresher, sync_interval=0.1, refresh_debounce_seconds=0.0),
        )
        notices = [
            LiveEventNotice(
                seq=1,
                occurred_at_unix_ms=1000,
                source="domain",
                kind="lifecycle",
                vm_id=uuid4(),
                domain_uuid=uuid4(),
                node_id=uuid4(),
                cluster_id=uuid4(),
            )
        ]
        await watcher._refresh_batch(uuid4(), notices)
        assert refresher.node_polls == 1
        await watcher.stop()
    finally:
        await db.dispose()
