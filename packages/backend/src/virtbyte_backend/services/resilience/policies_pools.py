"""
Cluster resilience policies, CPU/memory resource pools, and VM/Host affinity rules.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import ClusterNotFoundError, InvalidRequestError
from virtbyte_backend.models import AffinityRule, ClusterResiliencePolicy, ResourcePool
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.resilience import (
    AffinityRuleCreate,
    AffinityRuleView,
    ClusterResiliencePolicyUpdate,
    ClusterResiliencePolicyView,
    ResourcePoolCreate,
    ResourcePoolView,
)

__all__ = ["ResiliencePolicyCoordinator", "affinity_view"]


def affinity_view(rule: AffinityRule) -> AffinityRuleView:
    """
    Convert an ``AffinityRule`` ORM row into an API view model.

    :param rule: affinity rule ORM model.
    """
    return AffinityRuleView(
        id=rule.id,
        cluster_id=rule.cluster_id,
        name=rule.name,
        rule_type=rule.rule_type,
        enabled=rule.enabled,
        vm_ids=[UUID(v) for v in rule.vm_ids_json],
        node_ids=[UUID(n) for n in rule.node_ids_json],
        created_at=rule.created_at,
    )


class ResiliencePolicyCoordinator:
    """
    Manages cluster HA/DRS policies, resource pools, and placement affinity rules.
    """

    def __init__(
        self,
        session: AsyncSession,
        clock: Clock,
    ) -> None:
        """
        Initialise the cluster resilience policy coordinator.

        :param session: request database session.
        :param clock: current UTC clock.
        """
        self._session = session
        self._repo = ResilienceRepository(session)
        self._clusters = ClusterRepository(session)
        self._audit = AuditRepository(session)
        self._clock = clock

    async def get_policy(self, cluster_id: UUID) -> ClusterResiliencePolicyView:
        """
        Return the active Cluster HA/DRS policy, or default settings if unconfigured.

        :param cluster_id: target cluster UUID.
        :return: The active Cluster HA/DRS policy, or default settings if unconfigured.
        """
        await self.require_cluster(cluster_id)
        row = await self._repo.get_policy(cluster_id)
        if row is not None:
            return ClusterResiliencePolicyView.model_validate(row)

        return ClusterResiliencePolicyView(
            cluster_id=cluster_id,
            ha_enabled=False,
            host_monitoring_enabled=True,
            admission_control_percent=25,
            restart_priority="medium",
            fencing_mode="shutdown",
            drs_enabled=False,
            drs_mode="manual",
            drs_migration_threshold=3,
            target_imbalance_percent=15,
            proactive_ha_enabled=False,
            proactive_ha_mode="evacuate",
            dpm_enabled=False,
            dpm_mode="manual",
            dpm_min_active_hosts=1,
            dpm_utilization_low_percent=25,
            dpm_utilization_high_percent=75,
            updated_at=self._clock(),
        )

    async def upsert_policy(
        self, cluster_id: UUID, body: ClusterResiliencePolicyUpdate, *, audit: AuditContext
    ) -> ClusterResiliencePolicyView:
        """
        Create or update Cluster HA and DRS policies.

        :param cluster_id: cluster UUID.
        :param body: desired HA and DRS configuration.
        :param audit: actor and request correlation ID.

        """
        await self.require_cluster(cluster_id)
        now = self._clock()
        row = await self._repo.get_policy(cluster_id)
        if row is None:
            row = self._repo.add_policy(ClusterResiliencePolicy(cluster_id=cluster_id))

        row.ha_enabled = body.ha_enabled
        row.host_monitoring_enabled = body.host_monitoring_enabled
        row.admission_control_percent = body.admission_control_percent
        row.restart_priority = body.restart_priority
        row.fencing_mode = body.fencing_mode

        row.drs_enabled = body.drs_enabled
        row.drs_mode = body.drs_mode
        row.drs_migration_threshold = body.drs_migration_threshold
        row.target_imbalance_percent = body.target_imbalance_percent

        row.proactive_ha_enabled = body.proactive_ha_enabled
        row.proactive_ha_mode = body.proactive_ha_mode
        row.dpm_enabled = body.dpm_enabled
        row.dpm_mode = body.dpm_mode

        row.dpm_min_active_hosts = body.dpm_min_active_hosts
        row.dpm_utilization_low_percent = body.dpm_utilization_low_percent
        row.dpm_utilization_high_percent = body.dpm_utilization_high_percent
        row.updated_at = now

        self._record_audit(cluster_id, audit, "cluster.resilience_policy_updated", body.model_dump())
        await self._session.flush()
        return ClusterResiliencePolicyView.model_validate(row)

    async def list_resource_pools(self, cluster_id: UUID) -> list[ResourcePoolView]:
        """
        List CPU/memory resource pools in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of cPU/memory resource pools in a cluster.
        """
        await self.require_cluster(cluster_id)
        return [ResourcePoolView.model_validate(item) for item in await self._repo.list_resource_pools(cluster_id)]

    async def create_resource_pool(
        self, cluster_id: UUID, body: ResourcePoolCreate, *, audit: AuditContext
    ) -> ResourcePoolView:
        """
        Create a cluster CPU/memory resource pool.

        :param cluster_id: cluster UUID.
        :param body: shares, reservations and optional limits.
        :param audit: actor and request correlation ID.

        """
        await self.require_cluster(cluster_id)
        pool = self._repo.add_resource_pool(
            ResourcePool(
                cluster_id=cluster_id,
                project_id=body.project_id,
                name=body.name.strip(),
                cpu_shares=body.cpu_shares,
                cpu_reservation_cores=body.cpu_reservation_cores,
                cpu_limit_cores=body.cpu_limit_cores,
                memory_shares=body.memory_shares,
                memory_reservation_mb=body.memory_reservation_mb,
                memory_limit_mb=body.memory_limit_mb,
            )
        )
        await self._session.flush()
        self._record_audit(cluster_id, audit, "cluster.resource_pool_created", {"name": pool.name})
        return ResourcePoolView.model_validate(pool)

    async def delete_resource_pool(self, cluster_id: UUID, pool_id: UUID) -> None:
        """
        Delete a resource pool from a cluster.

        :param cluster_id: cluster UUID.
        :param pool_id: resource pool UUID.
        """
        row = await self._repo.get_resource_pool(cluster_id, pool_id)
        if row is None:
            raise InvalidRequestError(f"resource pool {pool_id} not found")

        await self._repo.delete_resource_pool(row)

    async def list_affinity_rules(self, cluster_id: UUID) -> list[AffinityRuleView]:
        """
        List VM/Host affinity and anti-affinity rules in a cluster.

        :param cluster_id: cluster UUID.
        :return: The list of vM/Host affinity and anti-affinity rules in a cluster.
        """
        await self.require_cluster(cluster_id)
        return [affinity_view(rule) for rule in await self._repo.list_affinity_rules(cluster_id)]

    async def create_affinity_rule(
        self, cluster_id: UUID, body: AffinityRuleCreate, *, audit: AuditContext
    ) -> AffinityRuleView:
        """
        Create a VM/Host placement rule for DRS and HA.

        :param cluster_id: cluster UUID.
        :param body: rule definition.
        :param audit: actor and request correlation ID.

        """
        await self.require_cluster(cluster_id)
        is_host_rule = body.rule_type in ("vm_to_host_should", "vm_to_host_must")
        if is_host_rule and not body.node_ids:
            raise InvalidRequestError("vm-to-host affinity rules require at least one target node_id")

        rule = self._repo.add_affinity_rule(
            AffinityRule(
                cluster_id=cluster_id,
                name=body.name.strip(),
                rule_type=body.rule_type,
                enabled=body.enabled,
                vm_ids_json=[str(v) for v in body.vm_ids],
                node_ids_json=[str(n) for n in body.node_ids],
            )
        )
        await self._session.flush()
        self._record_audit(cluster_id, audit, "cluster.affinity_rule_created", {"rule_type": rule.rule_type})
        return affinity_view(rule)

    async def delete_affinity_rule(self, cluster_id: UUID, rule_id: UUID) -> None:
        """
        Delete a placement affinity rule.

        :param cluster_id: cluster UUID.
        :param rule_id: rule UUID.
        """
        row = await self._repo.get_affinity_rule(cluster_id, rule_id)
        if row is None:
            raise InvalidRequestError(f"affinity rule {rule_id} not found")

        await self._repo.delete_affinity_rule(row)

    async def require_cluster(self, cluster_id: UUID) -> None:
        """
        Verify ``cluster_id`` exists cleanly.

        :param cluster_id: cluster UUID.
        """
        if await self._clusters.get(cluster_id) is None:
            raise ClusterNotFoundError(str(cluster_id))

    def _record_audit(self, cluster_id: UUID, audit: AuditContext, action: str, details: dict[str, object]) -> None:
        """
        Record a cluster resilience management audit entry.

        :param cluster_id: cluster UUID.
        :param audit: actor and request correlation ID.
        :param action: audit action identifier.

        :param details: structured detail map.
        """
        self._audit.management(ManagementAuditTarget(cluster_id=cluster_id), action, audit, details)
