"""
Periodic housekeeping and post-poll callbacks wired into ``Collector`` by ``lifespan``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.backups import BackupService
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.enterprise import TenancyService
from virtbyte_backend.services.inventory import InventoryService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.operations_ha import AutomationService, MonitoringService
from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig
from virtbyte_backend.services.operations_ha.scheduler import ScheduleDispatchers
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.reconciliation import ReconciliationService
from virtbyte_backend.services.resilience import ResilienceService
from virtbyte_backend.services.snapshots import SnapshotService
from virtbyte_backend.services.storage_ops import DatastoreClusterService, StorageOpsService
from virtbyte_backend.services.storage_ops.port import StorageRuntime

__all__ = ["CollectorHookSettings", "CollectorHooks"]


@dataclass(frozen=True, slots=True)
class CollectorHookSettings:
    """
    Policy and timing configuration for periodic collector work.
    """

    placement: PlacementPolicy
    clock: Clock
    event_retention: timedelta
    delivery: AlertDeliveryConfig


class CollectorHooks:
    """
    Maintenance and telemetry callbacks for the collector.
    """

    def __init__(
        self, database: Database, agents: AgentClient, settings: CollectorHookSettings, wake: Callable[[], None] | None
    ) -> None:
        """
        Initialize the periodic work and telemetry callbacks.

        :param database: database handle.
        :param agents: mTLS agent client.
        :param settings: policy and timing configuration.
        :param wake: callback waking the task engine after dispatch.
        """
        self._database = database
        self._agents = agents
        self._settings = settings
        self._wake = wake
        self._prev_vm_cpu: dict[UUID, tuple[int, int]] = {}

    async def housekeeping_round(self) -> None:
        """
        Prune expired events, run schedules, meter projects, and run HA/DRS ticks.
        """
        async with self._database.transaction() as session:
            admission, compute, management = self._vm_services(session)
            clock = self._settings.clock
            policy = self._settings.placement.freshness

            await InventoryService(session, policy, clock).prune_events(self._settings.event_retention)
            await self._run_schedules(session, admission, compute, management)
            await self._run_cluster_ticks(session, admission, management)

    async def after_poll_hooks(self, node_id: UUID) -> None:
        """
        Reconcile drift and evaluate alarm rules after polling the node.

        :param node_id: polled node UUID.
        """
        if len(self._prev_vm_cpu) > 4096:
            self._prev_vm_cpu.clear()

        async with self._database.transaction() as session:
            admission, _, management = self._vm_services(session)
            clock = self._settings.clock
            policy = self._settings.placement.freshness

            await ReconciliationService(session, admission, management, policy, clock).reconcile_node(node_id)
            node = await NodeRepository(session).get(node_id)
            if node is not None:
                await MonitoringService(session, clock, delivery_config=self._settings.delivery).record_node_telemetry(
                    node, prev_vm_cpu=self._prev_vm_cpu
                )

    def _vm_services(self, session: AsyncSession) -> tuple[Admission, ComputeService, ManagementService]:
        """
        Compose the request-scoped VM services for the current transaction.

        :param session: current transaction.
        """
        clock = self._settings.clock
        policy = self._settings.placement.freshness
        admission = Admission(session, policy, clock)

        compute = ComputeService(session, admission, policy, clock)
        provisioning = ProvisioningService(session, admission, self._settings.placement, clock)
        return admission, compute, ManagementService(session, admission, compute, provisioning, clock)

    async def _run_schedules(
        self, session: AsyncSession, admission: Admission, compute: ComputeService, management: ManagementService
    ) -> None:
        """
        Execute due schedules and take metering samples.

        :param session: housekeeping transaction.
        :param admission: shared task admission service.
        :param compute: power operation dispatcher.
        :param management: VM management service.
        """
        clock = self._settings.clock
        snapshots = SnapshotService(session, admission, management, clock)
        backups = BackupService(session, admission, management, clock)
        tenancy = TenancyService(session, admission, clock)

        await AutomationService(session, clock).run_due_schedules(
            ScheduleDispatchers(compute, snapshots, backups, tenancy), on_dispatched=self._wake
        )
        if await backups.run_due_schedules() > 0 and self._wake is not None:
            self._wake()

        await tenancy.meter_all_projects()

    async def _run_cluster_ticks(
        self, session: AsyncSession, admission: Admission, management: ManagementService
    ) -> None:
        """
        Run compute and storage cluster background planning within the housekeeping transaction.

        :param session: housekeeping transaction.
        :param admission: shared task admission service.
        :param management: VM management service.
        """
        clock = self._settings.clock
        policy = self._settings.placement.freshness
        await ResilienceService(session, admission, self._agents, clock).run_background_ticks(
            policy, on_dispatched=self._wake
        )

        storage_ops = StorageOpsService(
            session, admission, management, StorageRuntime(clock, agents=self._agents, store=None)
        )
        await DatastoreClusterService(session, storage_ops, clock).run_background_ticks(on_dispatched=self._wake)
