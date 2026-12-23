"""
Cluster HA failover, DRS evaluation/application, and periodic background tick execution.
"""

import contextlib
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.resilience import ClusterSnapshot, compute_drs_plan, plan_ha_failover
from virtbyte_backend.errors import InvalidRequestError, NodeNotFoundError
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.models import DrsRecommendation, HaFailoverEvent
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.resilience import (
    DrsEvaluateResult,
    DrsRecommendationView,
    HaFailoverEventView,
    HaFailoverTriggerRequest,
    LiveMigrateRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.resilience.migration import LiveMigrationCoordinator
from virtbyte_backend.services.resilience.planning import (
    ClusterPlanRequest,
    cluster_planning_inputs,
    fence_failed_node,
    ha_event_view,
)
from virtbyte_backend.services.resilience.policies_pools import ResiliencePolicyCoordinator
from virtbyte_backend.services.resilience.ticks import ClusterTick, run_cluster_background_ticks
from virtbyte_contracts import VirtbyteError

__all__ = ["HaDrsCoordinator"]


class HaDrsCoordinator:
    """
    Coordinates HA host fencing/failover, DRS load balancing, and background resilience ticks.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agents: AgentClient | None,
        clock: Clock,
    ) -> None:
        """
        Initialise the HA and DRS coordinator.

        :param session: request database session.
        :param admission: shared VM locking, node freshness and task queueing.
        :param agents: optional mTLS agent client.
        :param clock: current UTC clock.
        """
        self._session = session
        self._admission = admission
        self._agents = agents
        self._clock = clock

        self._repo = ResilienceRepository(session)
        self._clusters = ClusterRepository(session)
        self._nodes = NodeRepository(session)
        self._vms = ManagedVmRepository(session)
        self._audit = AuditRepository(session)

        self.policies = ResiliencePolicyCoordinator(session, clock)
        self.migrations = LiveMigrationCoordinator(session, admission, agents, self._repo)

    async def trigger_ha_failover(
        self, cluster_id: UUID, body: HaFailoverTriggerRequest, *, audit: AuditContext
    ) -> HaFailoverEventView:
        """
        Execute HA host fencing and restart planning for VMs from a failed node.

        :param cluster_id: cluster UUID.
        :param body: failed node UUID, reason and dry-run option.
        :param audit: actor and request correlation ID.

        """
        await self.policies.require_cluster(cluster_id)
        policy = await self._repo.get_policy(cluster_id)
        admission_pct = policy.admission_control_percent if policy else 25
        fencing_mode = policy.fencing_mode if policy else "shutdown"

        failed_node = await self._nodes.get(body.failed_node_id)
        if failed_node is None or failed_node.cluster_id != cluster_id:
            raise NodeNotFoundError(str(body.failed_node_id))

        fencing_state = await fence_failed_node(self._agents, failed_node, fencing_mode, body)
        nodes, vms, rules = await cluster_planning_inputs(
            self._repo, self._admission, self._clock, ClusterPlanRequest(cluster_id, body.failed_node_id)
        )
        plan = plan_ha_failover(
            body.failed_node_id, ClusterSnapshot(nodes, vms, rules), admission_control_percent=admission_pct
        )

        restarted_ids: list[UUID] = []
        placements: dict[str, str] = {}
        now = self._clock()
        for vm_id, target_node_id in plan.restarts:
            restarted_ids.append(vm_id)
            placements[str(vm_id)] = str(target_node_id)
            if not body.dry_run:
                await self._relocate_for_ha(vm_id, target_node_id)

        if not body.dry_run:
            failed_node.maintenance = True
            failed_node.maintenance_reason = f"HA failover fenced: {body.reason}"[:512]

        event = self._repo.add_ha_event(
            HaFailoverEvent(
                cluster_id=cluster_id,
                failed_node_id=body.failed_node_id,
                fencing_state=fencing_state,
                restarted_vm_ids_json=[str(v) for v in restarted_ids],
                skipped_vm_ids_json=[str(v) for v in plan.skipped],
                placements_json=placements,
                reason=body.reason,
                completed_at=now,
            )
        )
        await self._session.flush()
        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id),
            "cluster.ha_failover",
            audit,
            {"failed_node_id": str(body.failed_node_id), "restarted": len(restarted_ids)},
        )
        return ha_event_view(event)

    async def list_ha_events(self, cluster_id: UUID) -> list[HaFailoverEventView]:
        """
        List HA failover history entries for a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of hA failover history entries for a cluster.
        """
        await self.policies.require_cluster(cluster_id)
        return [ha_event_view(item) for item in await self._repo.list_ha_events(cluster_id)]

    async def evaluate_drs(self, cluster_id: UUID) -> DrsEvaluateResult:
        """
        Compute current cluster imbalance and emit DRS migration recommendations.

        :param cluster_id: cluster UUID.
        :return: Current cluster imbalance and emit DRS migration recommendations.
        """
        await self.policies.require_cluster(cluster_id)
        policy = await self._repo.get_policy(cluster_id)
        target_imbalance = policy.target_imbalance_percent if policy else 15

        nodes, vms, rules = await cluster_planning_inputs(
            self._repo, self._admission, self._clock, ClusterPlanRequest(cluster_id)
        )
        imbalance_pct, proposals = compute_drs_plan(
            ClusterSnapshot(nodes, vms, rules), target_imbalance_percent=target_imbalance
        )

        await self._repo.clear_proposed_drs_recommendations(cluster_id)
        created: list[DrsRecommendation] = []
        for prop in proposals:
            rec = self._repo.add_drs_recommendation(
                DrsRecommendation(
                    cluster_id=cluster_id,
                    vm_id=prop.vm_id,
                    source_node_id=prop.source_node_id,
                    target_node_id=prop.target_node_id,
                    reason=prop.reason,
                    imbalance_before=prop.imbalance_before,
                    imbalance_after=prop.imbalance_after,
                    status="proposed",
                )
            )
            created.append(rec)

        await self._session.flush()
        return DrsEvaluateResult(
            cluster_id=cluster_id,
            current_imbalance_percent=imbalance_pct,
            recommendations=[DrsRecommendationView.model_validate(item) for item in created],
        )

    async def list_drs_recommendations(self, cluster_id: UUID) -> list[DrsRecommendationView]:
        """
        List DRS rebalance recommendations in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of dRS rebalance recommendations in a cluster.
        """
        await self.policies.require_cluster(cluster_id)
        rows = await self._repo.list_drs_recommendations(cluster_id)
        return [DrsRecommendationView.model_validate(item) for item in rows]

    async def apply_drs_recommendation(
        self, cluster_id: UUID, rec_id: UUID, *, context: OperationContext
    ) -> DrsRecommendationView:
        """
        Execute live migration for one proposed DRS recommendation.

        :param cluster_id: cluster UUID.
        :param rec_id: DRS recommendation UUID.
        :param context: actor, request correlation ID, and idempotency key.
        """
        rec = await self._repo.get_drs_recommendation(cluster_id, rec_id)
        if rec is None:
            raise InvalidRequestError(f"DRS recommendation {rec_id} not found")

        if rec.status != "proposed":
            raise InvalidRequestError(f"DRS recommendation {rec_id} is already {rec.status}")

        vm = await self._vms.get(rec.vm_id)
        if vm is None or vm.deleted_at is not None:
            raise InvalidRequestError("target VM no longer exists")

        op = await self.migrations.start_live_migration(
            vm.project_id,
            vm.id,
            LiveMigrateRequest(
                target_node_id=rec.target_node_id,
                expected_generation=vm.generation,
                require_shared_storage=False,
            ),
            context=context,
        )

        rec.status = "applied"
        rec.migration_id = op.id
        rec.applied_at = self._clock()
        await self._session.flush()
        return DrsRecommendationView.model_validate(rec)

    async def dismiss_drs_recommendation(self, cluster_id: UUID, rec_id: UUID) -> DrsRecommendationView:
        """
        Dismiss a proposed DRS recommendation without migrating the VM.

        :param cluster_id: cluster UUID.
        :param rec_id: DRS recommendation UUID.
        """
        rec = await self._repo.get_drs_recommendation(cluster_id, rec_id)
        if rec is None:
            raise InvalidRequestError(f"DRS recommendation {rec_id} not found")

        rec.status = "dismissed"
        await self._session.flush()
        return DrsRecommendationView.model_validate(rec)

    async def apply_all_drs_recommendations(
        self, cluster_id: UUID, *, context: OperationContext
    ) -> list[DrsRecommendationView]:
        """
        Apply all currently ``proposed`` DRS recommendations in ``cluster_id``.

        :param cluster_id: cluster UUID.
        :param context: actor, request correlation ID, and idempotency key.
        """
        await self.policies.require_cluster(cluster_id)
        proposed = [r for r in await self._repo.list_drs_recommendations(cluster_id) if r.status == "proposed"]
        for rec in proposed:
            with contextlib.suppress(VirtbyteError):
                await self.apply_drs_recommendation(
                    cluster_id,
                    rec.id,
                    context=OperationContext(
                        context.actor, f"{context.request_id}:{rec.id}", f"{context.key}-{rec.id}"
                    ),
                )

        return await self.list_drs_recommendations(cluster_id)

    async def run_background_ticks(
        self, freshness: FreshnessPolicy, *, on_dispatched: Callable[[], None] | None = None
    ) -> None:
        """
        Execute automated HA offline failover checks and DRS rebalance ticks per enabled cluster.

        :param freshness: active collector freshness thresholds.
        :param on_dispatched: optional callback invoked when automated migrations are queued.
        """
        await run_cluster_background_ticks(
            self,
            self._clusters,
            self._repo,
            ClusterTick(freshness, self._clock(), on_dispatched),
        )

    async def _relocate_for_ha(self, vm_id: UUID, target_node_id: UUID) -> None:
        """
        Move an HA-restarted VM record to its healthy surviving host.

        :param vm_id: restarted VM UUID.
        :param target_node_id: chosen surviving host UUID.
        """
        vm = await self._vms.get(vm_id)
        if vm is None:
            return

        vm.node_id = target_node_id
        vm.desired_power = "running"
        vm.generation += 1
