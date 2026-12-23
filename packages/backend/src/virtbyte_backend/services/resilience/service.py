"""
Service facade for Live Migration (Slice 29), Cluster HA & DRS (Slice 30), and Fault Tolerance (Slice 31).
"""

from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.resilience import (
    AffinityRuleCreate,
    AffinityRuleView,
    ClusterResiliencePolicyUpdate,
    ClusterResiliencePolicyView,
    DrsEvaluateResult,
    DrsRecommendationView,
    FaultToleranceEnableRequest,
    FaultToleranceFailoverRequest,
    FaultTolerancePairView,
    HaFailoverEventView,
    HaFailoverTriggerRequest,
    LiveMigrateRequest,
    MigrationOperationView,
    ResourcePoolCreate,
    ResourcePoolView,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.resilience.fault_tolerance import FaultToleranceCoordinator
from virtbyte_backend.services.resilience.ha_drs import HaDrsCoordinator

__all__ = ["ResilienceService"]


class ResilienceService:
    """
    Coordinates live migration (Slice 29), Cluster HA & DRS (Slice 30), and Fault Tolerance (Slice 31).
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agents: AgentClient | None,
        clock: Clock,
    ) -> None:
        """
        Initialise the cluster resilience service.

        :param session: request database session.
        :param admission: shared VM lock, node freshness and task queue helper.
        :param agents: optional mTLS agent client for agent peer calls.
        :param clock: current UTC clock.
        """
        self._ha_drs = HaDrsCoordinator(session, admission, agents, clock)
        self._migrations = self._ha_drs.migrations
        self._policies = self._ha_drs.policies
        self._ft = FaultToleranceCoordinator(session, admission, clock)

    async def start_live_migration(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: LiveMigrateRequest,
        *,
        context: OperationContext,
    ) -> MigrationOperationView:
        """
        Validate prerequisites, prepare destination host agent, and queue live VM migration.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param body: migration destination and tuning parameters.
        :param context: actor, request correlation ID, and idempotency key.
        """
        return await self._migrations.start_live_migration(project_id, vm_id, body, context=context)

    async def list_migrations(self, project_id: UUID, vm_id: UUID) -> list[MigrationOperationView]:
        """
        List recent migration records for one VM.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :return: The list of recent migration records for one VM.
        """
        return await self._migrations.list_migrations(project_id, vm_id)

    async def get_policy(self, cluster_id: UUID) -> ClusterResiliencePolicyView:
        """
        Return the active Cluster HA/DRS policy, or default settings if unconfigured.

        :param cluster_id: target cluster UUID.
        :return: The active Cluster HA/DRS policy, or default settings if unconfigured.
        """
        return await self._policies.get_policy(cluster_id)

    async def upsert_policy(
        self, cluster_id: UUID, body: ClusterResiliencePolicyUpdate, *, audit: AuditContext
    ) -> ClusterResiliencePolicyView:
        """
        Create or update Cluster HA and DRS policies.

        :param cluster_id: cluster UUID.
        :param body: desired HA and DRS configuration.
        :param audit: actor and request correlation ID.

        """
        return await self._policies.upsert_policy(cluster_id, body, audit=audit)

    async def list_resource_pools(self, cluster_id: UUID) -> list[ResourcePoolView]:
        """
        List CPU/memory resource pools in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of cPU/memory resource pools in a cluster.
        """
        return await self._policies.list_resource_pools(cluster_id)

    async def create_resource_pool(
        self, cluster_id: UUID, body: ResourcePoolCreate, *, audit: AuditContext
    ) -> ResourcePoolView:
        """
        Create a cluster CPU/memory resource pool.

        :param cluster_id: cluster UUID.
        :param body: shares, reservations and optional limits.
        :param audit: actor and request correlation ID.

        """
        return await self._policies.create_resource_pool(cluster_id, body, audit=audit)

    async def delete_resource_pool(self, cluster_id: UUID, pool_id: UUID) -> None:
        """
        Delete a resource pool from a cluster.

        :param cluster_id: cluster UUID.
        :param pool_id: resource pool UUID.
        """
        await self._policies.delete_resource_pool(cluster_id, pool_id)

    async def list_affinity_rules(self, cluster_id: UUID) -> list[AffinityRuleView]:
        """
        List VM/Host affinity and anti-affinity rules in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of vM/Host affinity and anti-affinity rules in a cluster.
        """
        return await self._policies.list_affinity_rules(cluster_id)

    async def create_affinity_rule(
        self, cluster_id: UUID, body: AffinityRuleCreate, *, audit: AuditContext
    ) -> AffinityRuleView:
        """
        Create a VM/Host placement rule for DRS and HA.

        :param cluster_id: cluster UUID.
        :param body: rule definition.
        :param audit: actor and request correlation ID.

        """
        return await self._policies.create_affinity_rule(cluster_id, body, audit=audit)

    async def delete_affinity_rule(self, cluster_id: UUID, rule_id: UUID) -> None:
        """
        Delete a placement affinity rule.

        :param cluster_id: cluster UUID.
        :param rule_id: rule UUID.
        """
        await self._policies.delete_affinity_rule(cluster_id, rule_id)

    async def trigger_ha_failover(
        self, cluster_id: UUID, body: HaFailoverTriggerRequest, *, audit: AuditContext
    ) -> HaFailoverEventView:
        """
        Execute HA host fencing and restart planning for VMs from a failed node.

        :param cluster_id: cluster UUID.
        :param body: failed node UUID, reason and dry-run option.
        :param audit: actor and request correlation ID.

        """
        return await self._ha_drs.trigger_ha_failover(cluster_id, body, audit=audit)

    async def list_ha_events(self, cluster_id: UUID) -> list[HaFailoverEventView]:
        """
        List HA failover history entries for a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of hA failover history entries for a cluster.
        """
        return await self._ha_drs.list_ha_events(cluster_id)

    async def evaluate_drs(self, cluster_id: UUID) -> DrsEvaluateResult:
        """
        Compute current cluster imbalance and emit DRS migration recommendations.

        :param cluster_id: cluster UUID.
        :return: Current cluster imbalance and emit DRS migration recommendations.
        """
        return await self._ha_drs.evaluate_drs(cluster_id)

    async def list_drs_recommendations(self, cluster_id: UUID) -> list[DrsRecommendationView]:
        """
        List DRS rebalance recommendations in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of dRS rebalance recommendations in a cluster.
        """
        return await self._ha_drs.list_drs_recommendations(cluster_id)

    async def apply_drs_recommendation(
        self, cluster_id: UUID, rec_id: UUID, *, context: OperationContext
    ) -> DrsRecommendationView:
        """
        Execute live migration for one proposed DRS recommendation.

        :param cluster_id: cluster UUID.
        :param rec_id: DRS recommendation UUID.
        :param context: actor, request correlation ID, and idempotency key.
        """
        return await self._ha_drs.apply_drs_recommendation(cluster_id, rec_id, context=context)

    async def dismiss_drs_recommendation(self, cluster_id: UUID, rec_id: UUID) -> DrsRecommendationView:
        """
        Dismiss a proposed DRS recommendation without migrating the VM.

        :param cluster_id: cluster UUID.
        :param rec_id: DRS recommendation UUID.
        """
        return await self._ha_drs.dismiss_drs_recommendation(cluster_id, rec_id)

    async def apply_all_drs_recommendations(
        self, cluster_id: UUID, *, context: OperationContext
    ) -> list[DrsRecommendationView]:
        """
        Apply all proposed DRS recommendations for ``cluster_id``.

        :param cluster_id: cluster UUID.
        :param context: actor, request correlation ID, and idempotency key.
        """
        return await self._ha_drs.apply_all_drs_recommendations(cluster_id, context=context)

    async def get_fault_tolerance(self, project_id: UUID, vm_id: UUID) -> FaultTolerancePairView | None:
        """
        Return the Fault Tolerance lockstep pairing for a VM if configured.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :return: The Fault Tolerance lockstep pairing for a VM if configured.
        """
        return await self._ft.get_fault_tolerance(project_id, vm_id)

    async def enable_fault_tolerance(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: FaultToleranceEnableRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Enable experimental QEMU COLO lockstep secondary pairing for a VM (Slice 31).

        :param project_id: owning project UUID.
        :param vm_id: protected primary VM UUID.
        :param body: secondary node placement and checkpoint parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        return await self._ft.enable_fault_tolerance(project_id, vm_id, body, context=context)

    async def failover_fault_tolerance(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: FaultToleranceFailoverRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Promote a VM's Fault Tolerance secondary host to active primary.

        :param project_id: owning project UUID.
        :param vm_id: protected VM UUID.
        :param body: expected generation guard.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        return await self._ft.failover_fault_tolerance(project_id, vm_id, body, context=context)

    async def disable_fault_tolerance(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Tear down lockstep Fault Tolerance protection for a VM.

        :param project_id: owning project UUID.
        :param vm_id: protected VM UUID.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        return await self._ft.disable_fault_tolerance(project_id, vm_id, context=context)

    async def run_background_ticks(
        self, freshness: FreshnessPolicy, *, on_dispatched: Callable[[], None] | None = None
    ) -> None:
        """
        Execute automated HA offline failover checks and DRS rebalance ticks per enabled cluster.

        :param freshness: active collector freshness thresholds.
        :param on_dispatched: optional callback invoked when automated migrations are queued.
        """
        await self._ha_drs.run_background_ticks(freshness, on_dispatched=on_dispatched)
