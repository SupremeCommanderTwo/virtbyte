"""
Service orchestration for Datastore Clusters, members, affinity rules, and SDRS evaluation/apply.
"""

import contextlib
from collections.abc import Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.sdrs import (
    AffinityRuleFact,
    DiskPlacement,
    cluster_imbalance_pct,
)
from virtbyte_backend.domain.sdrs_planner import SdrsOptions, recommend_sdrs_moves
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    DatastoreClusterConflictError,
    DatastoreClusterNotFoundError,
    HostPoolNotFoundError,
    StoragePolicyNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.models import (
    DatastoreCluster,
    DatastoreClusterMember,
    SdrsRecommendation,
    StorageAffinityRule,
)
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_clusters import StorageClusterRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.storage_clusters import (
    DatastoreClusterCreate,
    DatastoreClusterView,
    DatastoreMemberUpsert,
    SdrsEvaluateResult,
    SdrsRecommendationView,
    StorageAffinityRuleCreate,
    StorageAffinityRuleView,
)
from virtbyte_backend.services.storage_ops.cluster_views import (
    load_pool_metrics,
    render_cluster_view,
    render_recommendations,
    rule_to_view,
)
from virtbyte_backend.services.storage_ops.disk_move import DiskMoveInput
from virtbyte_backend.services.storage_ops.service import StorageOpsService
from virtbyte_contracts import VirtbyteError

__all__ = ["DatastoreClusterService"]


class DatastoreClusterService:
    """
    Manages Datastore Clusters, pool memberships, affinity rules, and SDRS evaluation/apply.
    """

    def __init__(self, session: AsyncSession, ops_service: StorageOpsService, clock: Clock) -> None:
        """
        Initialise the datastore cluster service.

        :param session: request-scoped SQLAlchemy async session.
        :param ops_service: facade storage service for executing disk moves.
        :param clock: current UTC clock.
        """
        self._ops_service = ops_service
        self._clock = clock

        self._repo = StorageClusterRepository(session)
        self._ops = StorageOpsRepository(session)
        self._storage = StorageRepository(session)
        self._vms = ManagedVmRepository(session)

    async def list_clusters(self) -> list[DatastoreClusterView]:
        """
        List all datastore clusters with aggregated pool utilization and member details.

        :return: All datastore clusters with aggregated pool utilization and member details.
        """
        clusters = await self._repo.list_clusters()
        return [await render_cluster_view(c, self._repo, self._storage) for c in clusters]

    async def create_cluster(self, body: DatastoreClusterCreate) -> DatastoreClusterView:
        """
        Create a datastore cluster configured with Storage DRS policies.

        :param body: cluster parameters and SDRS thresholds.
        """
        if await self._repo.name_taken(body.name):
            raise DatastoreClusterConflictError("that datastore cluster name is already in use")

        policy_id = body.default_policy_id
        if policy_id is not None:
            policy = await self._ops.get_policy(policy_id)
            if policy is None:
                raise StoragePolicyNotFoundError(str(policy_id))

        cluster = DatastoreCluster(
            name=body.name.strip(),
            cluster_id=body.cluster_id,
            description=body.description.strip(),
            sdrs_enabled=body.sdrs_enabled,
            sdrs_mode=body.sdrs_mode,
            space_utilization_threshold_pct=body.space_utilization_threshold_pct,
            max_imbalance_pct=body.max_imbalance_pct,
            default_policy_id=policy_id,
        )
        await self._repo.add_cluster(cluster)
        return await render_cluster_view(cluster, self._repo, self._storage)

    async def delete_cluster(self, dc_id: UUID) -> None:
        """
        Delete a datastore cluster along with its memberships and recommendations.

        :param dc_id: datastore cluster UUID.
        """
        cluster = await self._require_cluster(dc_id)
        await self._repo.delete_cluster(cluster)

    async def upsert_member(self, dc_id: UUID, body: DatastoreMemberUpsert) -> DatastoreClusterView:
        """
        Attach a pool to ``dc_id`` or update its maintenance mode / placement weight.

        :param dc_id: datastore cluster UUID.
        :param body: target pool UUID and flags.
        """
        cluster = await self._require_cluster(dc_id)
        pool = await self._repo.get_pool(body.pool_id)
        if pool is None:
            raise HostPoolNotFoundError(str(body.pool_id))

        existing = await self._repo.get_member(dc_id, body.pool_id)
        if existing is None:
            member = DatastoreClusterMember(
                datastore_cluster_id=dc_id,
                pool_id=body.pool_id,
                maintenance_mode=body.maintenance_mode,
                weight=body.weight,
            )
            await self._repo.add_member(member)
        else:
            existing.maintenance_mode = body.maintenance_mode
            existing.weight = body.weight

        return await render_cluster_view(cluster, self._repo, self._storage)

    async def remove_member(self, dc_id: UUID, pool_id: UUID) -> None:
        """
        Detach ``pool_id`` from datastore cluster ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param pool_id: storage pool UUID.
        """
        await self._require_cluster(dc_id)
        member = await self._repo.get_member(dc_id, pool_id)
        if member is None:
            raise HostPoolNotFoundError(str(pool_id))

        await self._repo.delete_member(member)

    async def create_affinity_rule(self, dc_id: UUID, body: StorageAffinityRuleCreate) -> StorageAffinityRuleView:
        """
        Add a storage anti-affinity rule inside ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param body: rule definition.
        """
        await self._require_cluster(dc_id)
        if await self._repo.rule_name_taken(dc_id, body.name):
            raise DatastoreClusterConflictError("that storage affinity rule name already exists")

        rule = StorageAffinityRule(
            datastore_cluster_id=dc_id,
            name=body.name.strip(),
            rule_type=body.rule_type,
            vm_ids=[str(vm_id) for vm_id in body.vm_ids],
            enabled=body.enabled,
        )
        await self._repo.add_rule(rule)
        return rule_to_view(rule)

    async def delete_affinity_rule(self, dc_id: UUID, rule_id: UUID) -> None:
        """
        Remove a storage affinity rule from ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :param rule_id: rule UUID.
        """
        await self._require_cluster(dc_id)
        rule = await self._repo.get_rule(dc_id, rule_id)
        if rule is None:
            raise DatastoreClusterNotFoundError("storage affinity rule not found")

        await self._repo.delete_rule(rule)

    async def evaluate_sdrs(self, dc_id: UUID) -> SdrsEvaluateResult:
        """
        Evaluate SDRS balancing, maintenance evacuation, and anti-affinity rules for ``dc_id``.

        :param dc_id: datastore cluster UUID.
        """
        cluster = await self._require_cluster(dc_id)
        metrics = await load_pool_metrics(dc_id, self._repo, self._storage)
        disk_rows = await self._repo.list_ready_disks_in_pools([m.pool_id for m in metrics])

        rules = await self._repo.list_rules(dc_id)
        policies = {p.id: list(p.pool_types) for p in await self._repo.list_all_policies()}
        placements = [
            DiskPlacement(
                disk_id=disk.id,
                vm_id=disk.vm_id,
                node_id=vm.node_id,
                pool_id=disk.pool_id,
                capacity_bytes=disk.capacity_bytes,
                volume_name=disk.volume_name,
                storage_policy_id=disk.storage_policy_id or vm.storage_policy_id,
            )
            for disk, vm in disk_rows
        ]

        rule_facts = [
            AffinityRuleFact(
                rule_type=rule.rule_type,
                vm_ids=tuple(UUID(v) for v in (rule.vm_ids or [])),
                enabled=rule.enabled,
            )
            for rule in rules
        ]
        if cluster.sdrs_enabled:
            planned = recommend_sdrs_moves(
                metrics,
                placements,
                rule_facts,
                SdrsOptions(
                    utilization_threshold_pct=cluster.space_utilization_threshold_pct,
                    max_imbalance_pct=cluster.max_imbalance_pct,
                    allowed_pool_types_by_policy=policies,
                ),
            )
        else:
            planned = []

        await self._repo.clear_pending_recommendations(dc_id)
        created = [
            SdrsRecommendation(
                datastore_cluster_id=dc_id,
                disk_id=item.disk_id,
                vm_id=item.vm_id,
                source_pool_id=item.source_pool_id,
                target_pool_id=item.target_pool_id,
                reason=item.reason,
                source_util_pct=item.source_util_pct,
                target_util_pct=item.target_util_pct,
                status="PENDING",
            )
            for item in planned
        ]
        if created:
            await self._repo.add_recommendations(created)

        views = await render_recommendations(created, self._repo, self._ops, self._vms)
        return SdrsEvaluateResult(
            datastore_cluster_id=dc_id,
            imbalance_pct=cluster_imbalance_pct(metrics),
            generated=len(created),
            recommendations=views,
        )

    async def list_recommendations(self, dc_id: UUID) -> list[SdrsRecommendationView]:
        """
        List stored SDRS recommendations for ``dc_id``.

        :param dc_id: datastore cluster UUID.
        :return: The list of stored SDRS recommendations for ``dc_id``.
        """
        await self._require_cluster(dc_id)
        rows = await self._repo.list_recommendations(dc_id)
        return await render_recommendations(rows, self._repo, self._ops, self._vms)

    async def apply_recommendation(self, dc_id: UUID, rec_id: UUID, *, audit: AuditContext) -> SdrsRecommendationView:
        """
        Apply a pending SDRS recommendation by scheduling a live/offline disk move task.

        :param dc_id: datastore cluster UUID.
        :param rec_id: recommendation UUID.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(dc_id)
        rec = await self._repo.get_recommendation(dc_id, rec_id)
        if rec is None:
            raise DatastoreClusterNotFoundError("SDRS recommendation not found")

        if rec.status != "PENDING":
            raise DatastoreClusterConflictError(f"recommendation is already {rec.status}")

        vm = await self._vms.get(rec.vm_id)
        if vm is None or vm.deleted_at is not None:
            raise VmNotFoundError(str(rec.vm_id))

        guest_state = await self._vms.guest_state(vm)
        live = guest_state in ("running", "paused")
        accepted = await self._ops_service.move_disk(
            VmRef(vm.project_id, vm.id),
            rec.disk_id,
            body=DiskMoveInput(rec.target_pool_id, vm.generation, live=live),
            context=OperationContext(audit.actor, audit.request_id, f"sdrs-{rec.id}"),
        )
        rec.status = "APPLIED"
        rec.task_id = accepted.task_id

        rec.resolved_at = self._clock()
        views = await render_recommendations([rec], self._repo, self._ops, self._vms)
        return views[0]

    async def dismiss_recommendation(self, dc_id: UUID, rec_id: UUID) -> SdrsRecommendationView:
        """
        Mark a pending SDRS recommendation dismissed.

        :param dc_id: datastore cluster UUID.
        :param rec_id: recommendation UUID.
        """
        await self._require_cluster(dc_id)
        rec = await self._repo.get_recommendation(dc_id, rec_id)
        if rec is None:
            raise DatastoreClusterNotFoundError("SDRS recommendation not found")

        if rec.status != "PENDING":
            raise DatastoreClusterConflictError(f"recommendation is already {rec.status}")

        rec.status = "DISMISSED"
        rec.resolved_at = self._clock()
        views = await render_recommendations([rec], self._repo, self._ops, self._vms)
        return views[0]

    async def apply_all_recommendations(self, dc_id: UUID, *, audit: AuditContext) -> list[SdrsRecommendationView]:
        """
        Apply all ``PENDING`` SDRS recommendations in ``dc_id``, skipping busy or invalid moves.

        :param dc_id: datastore cluster UUID.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(dc_id)
        pending = await self._repo.list_recommendations(dc_id, status="PENDING")
        for rec in pending:
            with contextlib.suppress(VirtbyteError):
                await self.apply_recommendation(
                    dc_id, rec.id, audit=AuditContext(audit.actor, f"{audit.request_id}:{rec.id}")
                )

        return await self.list_recommendations(dc_id)

    async def run_background_ticks(self, *, on_dispatched: Callable[[], None] | None = None) -> int:
        """
        Evaluate SDRS for all enabled datastore clusters and auto-apply when ``sdrs_mode == 'automated'``.

        :param on_dispatched: optional callback invoked when automated disk moves are queued.
        """
        dispatched = 0
        for cluster in await self._repo.list_clusters():
            if not cluster.sdrs_enabled:
                continue

            with contextlib.suppress(VirtbyteError):
                result = await self.evaluate_sdrs(cluster.id)
                if cluster.sdrs_mode == "automated" and result.recommendations:
                    updated = await self.apply_all_recommendations(
                        cluster.id, audit=AuditContext("system:sdrs", f"sdrs:{cluster.id}")
                    )
                    dispatched += sum(1 for item in updated if item.status == "APPLIED" and item.task_id is not None)

        if dispatched > 0 and on_dispatched is not None:
            on_dispatched()

        return dispatched

    async def _require_cluster(self, dc_id: UUID) -> DatastoreCluster:
        """
        Fetch a datastore cluster or raise 404.

        :param dc_id: datastore cluster UUID.
        :return: A datastore cluster or raise 404.
        """
        cluster = await self._repo.get_cluster(dc_id)
        if cluster is None:
            raise DatastoreClusterNotFoundError(str(dc_id))

        return cluster
