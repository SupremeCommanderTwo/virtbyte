"""
Application service coordinating Proactive HA host degradation handling and Distributed Power Management (DPM).
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.proactive_dpm import (
    DpmHostInput,
    DpmPolicy,
    DpmVmLoad,
    HealthSignalInput,
    compute_dpm_recommendations,
    evaluate_proactive_signal,
)
from virtbyte_backend.errors import ClusterNotFoundError, InvalidRequestError, NodeNotFoundError
from virtbyte_backend.models import DpmRecommendation, HostPowerState, Node, ProactiveHealthEvent
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.proactive_dpm import ProactiveDpmRepository
from virtbyte_backend.schemas.host_lifecycle import HostEvacuateBody
from virtbyte_backend.schemas.nodes import MaintenanceRequest
from virtbyte_backend.schemas.proactive_dpm import (
    DpmEvaluateResult,
    DpmRecommendationView,
    HostPowerStateView,
    ProactiveHealthEventView,
    ProactiveHealthSignalRequest,
)
from virtbyte_backend.services.host_lifecycle import HostLifecycleService

__all__ = ["ProactiveDpmService"]


class ProactiveDpmService:
    """
    Handles Proactive HA degradation quarantine/evacuation and DPM host power-saving recommendations.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Bind cluster, resilience, and audit repositories.

        :param session: request database session.
        :param policy: node freshness thresholds.
        :param clock: current UTC clock.
        """
        self._clusters = ClusterRepository(session)
        self._repo = ProactiveDpmRepository(session)
        self._audit = AuditRepository(session)
        self._policy = policy
        self._clock = clock

    async def list_health_events(self, cluster_id: UUID) -> list[ProactiveHealthEventView]:
        """
        List recent Proactive HA health events recorded in ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of recent Proactive HA health events recorded in ``cluster_id``.
        """
        await self._require_cluster(cluster_id)
        names = {n.id: n.name for n in await self._repo.cluster_nodes(cluster_id)}
        events = await self._repo.list_health_events(cluster_id)
        return [ProactiveHealthEventView.of(ev, names.get(ev.node_id, str(ev.node_id))) for ev in events]

    async def report_health_signal(
        self,
        cluster_id: UUID,
        body: ProactiveHealthSignalRequest,
        *,
        lifecycle: HostLifecycleService,
        audit: AuditContext,
    ) -> ProactiveHealthEventView:
        """
        Record a host hardware/telemetry degradation signal and run quarantine or VM evacuation if enabled.

        :param cluster_id: cluster UUID.
        :param body: reported degradation signal payload.
        :param lifecycle: host lifecycle service used for VM drain/evacuation.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(cluster_id)
        node = next((n for n in await self._repo.cluster_nodes(cluster_id) if n.id == body.node_id), None)
        if node is None:
            raise NodeNotFoundError(str(body.node_id))

        policy = await self._repo.get_policy(cluster_id)
        verdict = evaluate_proactive_signal(
            HealthSignalInput(
                node_id=node.id,
                node_name=node.name,
                signal_source=body.signal_source,
                severity=body.severity,
                summary=body.summary.strip(),
                in_maintenance=node.maintenance,
            ),
            proactive_ha_enabled=policy.proactive_ha_enabled if policy else False,
            proactive_ha_mode=policy.proactive_ha_mode if policy else "evacuate",
        )

        evacuated_count = 0
        if verdict.should_evacuate:
            res = await lifecycle.evacuate(
                node.id,
                audit=audit,
                body=HostEvacuateBody.model_construct(
                    reason=verdict.reason[:256],
                    expected_version=node.configuration_version,
                    timeout_seconds=60,
                    dry_run=False,
                    exclude_vm_uuids=[],
                ),
            )
            evacuated_count = len(res.drained_vms)
        elif verdict.should_quarantine:
            await lifecycle.set_maintenance(
                node.id,
                MaintenanceRequest.model_construct(
                    enabled=True, reason=verdict.reason[:256], expected_version=node.configuration_version
                ),
                audit=audit,
            )

        event = ProactiveHealthEvent(
            cluster_id=cluster_id,
            node_id=node.id,
            signal_source=body.signal_source,
            severity=body.severity,
            summary=body.summary.strip(),
            action_taken=verdict.action,
            evacuated_vms=evacuated_count,
        )
        await self._repo.add_health_event(event)
        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id, node_id=node.id),
            "cluster.proactive_ha.signal",
            audit,
            {"action_taken": verdict.action, "evacuated_vms": evacuated_count},
        )
        return ProactiveHealthEventView.of(event, node.name)

    async def list_power_states(self, cluster_id: UUID) -> list[HostPowerStateView]:
        """
        Return DPM power states across all non-revoked nodes in ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: DPM power states across all non-revoked nodes in ``cluster_id``.
        """
        await self._require_cluster(cluster_id)
        nodes = await self._repo.cluster_nodes(cluster_id)
        states = await self._repo.list_power_states([n.id for n in nodes])
        return [
            HostPowerStateView.build(node_id=n.id, node_name=n.name, maintenance=n.maintenance, row=states.get(n.id))
            for n in nodes
        ]

    async def list_recommendations(self, cluster_id: UUID) -> list[DpmRecommendationView]:
        """
        List recent DPM standby and wake recommendations for ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of recent DPM standby and wake recommendations for ``cluster_id``.
        """
        await self._require_cluster(cluster_id)
        names = {n.id: n.name for n in await self._repo.cluster_nodes(cluster_id)}
        recs = await self._repo.list_recommendations(cluster_id)
        return [DpmRecommendationView.of(r, names.get(r.node_id, str(r.node_id))) for r in recs]

    async def evaluate_dpm(self, cluster_id: UUID, *, audit: AuditContext) -> DpmEvaluateResult:
        """
        Analyze current cluster utilization against DPM thresholds and store pending recommendations.

        :param cluster_id: cluster UUID.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(cluster_id)
        policy = await self._repo.get_policy(cluster_id)
        nodes = await self._repo.cluster_nodes(cluster_id)
        node_ids = [n.id for n in nodes]

        power_map = await self._repo.list_power_states(node_ids)
        running_vms = await self._repo.running_cluster_vms(node_ids)

        vm_usage: dict[UUID, list[int]] = {}
        vm_loads: list[DpmVmLoad] = []
        for vm in running_vms:
            cur = vm_usage.setdefault(vm.node_id, [0, 0])
            cur[0] += vm.vcpus
            cur[1] += vm.memory_bytes
            vm_loads.append(DpmVmLoad(vm_id=vm.id, node_id=vm.node_id, vcpus=vm.vcpus, memory_bytes=vm.memory_bytes))

        now = self._clock()
        host_inputs = [self._to_host_input(n, power_map.get(n.id), vm_usage.get(n.id, [0, 0]), now) for n in nodes]
        load_pct, candidates = compute_dpm_recommendations(
            host_inputs,
            vm_loads,
            DpmPolicy(
                policy.dpm_min_active_hosts if policy else 1,
                policy.dpm_utilization_low_percent if policy else 25,
                policy.dpm_utilization_high_percent if policy else 75,
            ),
        )

        await self._repo.clear_pending_recommendations(cluster_id)
        names = {n.id: n.name for n in nodes}
        saved_views: list[DpmRecommendationView] = []
        for cand in candidates:
            rec = DpmRecommendation(
                cluster_id=cluster_id,
                node_id=cand.node_id,
                action=cand.action,
                status="PENDING",
                reason=cand.reason,
                cluster_load_percent=cand.cluster_load_percent,
                migrations_planned=cand.migrations_planned,
            )
            await self._repo.add_recommendation(rec)
            saved_views.append(DpmRecommendationView.of(rec, names.get(rec.node_id, cand.node_name)))

        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id),
            "cluster.dpm.evaluate",
            audit,
            {"load_percent": load_pct, "recommendations": len(saved_views)},
        )
        return DpmEvaluateResult(cluster_id=cluster_id, cluster_load_percent=load_pct, recommendations=saved_views)

    async def apply_recommendation(
        self,
        cluster_id: UUID,
        rec_id: UUID,
        *,
        lifecycle: HostLifecycleService,
        audit: AuditContext,
    ) -> DpmRecommendationView:
        """
        Execute one ``PENDING`` DPM recommendation (evacuate & standby, or wake host).

        :param cluster_id: cluster UUID.
        :param rec_id: DPM recommendation UUID.
        :param lifecycle: host lifecycle service.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(cluster_id)
        rec = await self._repo.get_recommendation(cluster_id, rec_id)
        if rec is None or rec.status != "PENDING":
            raise InvalidRequestError("DPM recommendation is not pending or does not exist")

        node = next((n for n in await self._repo.cluster_nodes(cluster_id) if n.id == rec.node_id), None)
        if node is None:
            raise NodeNotFoundError(str(rec.node_id))

        now = self._clock()
        power_row = await self._repo.get_power_state(node.id)
        if power_row is None:
            power_row = HostPowerState(node_id=node.id)

        if rec.action == "enter_standby":
            if not node.maintenance:
                await lifecycle.evacuate(
                    node.id,
                    audit=audit,
                    body=HostEvacuateBody.model_construct(
                        reason="DPM standby consolidation",
                        expected_version=node.configuration_version,
                        timeout_seconds=60,
                        dry_run=False,
                        exclude_vm_uuids=[],
                    ),
                )

            power_row.power_state = "standby"
            power_row.last_reason = rec.reason
            power_row.last_transition_at = now
        else:
            if node.maintenance:
                await lifecycle.set_maintenance(
                    node.id,
                    MaintenanceRequest.model_construct(
                        enabled=False, reason=None, expected_version=node.configuration_version
                    ),
                    audit=audit,
                )

            power_row.power_state = "active"
            power_row.last_reason = rec.reason
            power_row.last_transition_at = now

        await self._repo.save_power_state(power_row)
        rec.status = "APPLIED"
        rec.applied_at = now
        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id, node_id=node.id),
            "cluster.dpm.apply",
            audit,
            {"recommendation_id": str(rec.id), "action": rec.action},
        )
        return DpmRecommendationView.of(rec, node.name)

    async def dismiss_recommendation(self, cluster_id: UUID, rec_id: UUID) -> DpmRecommendationView:
        """
        Mark a ``PENDING`` DPM recommendation as ``DISMISSED``.

        :param cluster_id: cluster UUID.
        :param rec_id: DPM recommendation UUID.
        """
        await self._require_cluster(cluster_id)
        rec = await self._repo.get_recommendation(cluster_id, rec_id)
        if rec is None or rec.status != "PENDING":
            raise InvalidRequestError("DPM recommendation is not pending or does not exist")

        rec.status = "DISMISSED"
        names = {n.id: n.name for n in await self._repo.cluster_nodes(cluster_id)}
        return DpmRecommendationView.of(rec, names.get(rec.node_id, str(rec.node_id)))

    async def _require_cluster(self, cluster_id: UUID) -> None:
        """
        Ensure ``cluster_id`` exists or raise ``ClusterNotFoundError``.

        :param cluster_id: cluster UUID.
        """
        if await self._clusters.get(cluster_id) is None:
            raise ClusterNotFoundError(str(cluster_id))

    def _to_host_input(self, node: Node, power: HostPowerState | None, usage: list[int], now: object) -> DpmHostInput:
        """
        Convert a ``Node`` ORM model + usage pair into a pure ``DpmHostInput``.

        :param node: cluster node ORM instance.
        :param power: optional DPM power state record.
        :param usage: ``[used_vcpus, used_memory_bytes]``.
        :param now: current UTC timestamp.
        """
        from datetime import datetime

        degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)
        ts = now if isinstance(now, datetime) else self._clock()
        healthy = (
            status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), ts, self._policy) == NodeStatus.ONLINE
        )
        host = node.host or {}
        return DpmHostInput(
            node_id=node.id,
            node_name=node.name,
            power_state=power.power_state if power is not None else "active",
            healthy=healthy,
            maintenance=node.maintenance,
            total_vcpus=int(host.get("logical_cpus") or 0),
            used_vcpus=usage[0],
            total_memory_bytes=int(host.get("memory_total_bytes") or 0),
            used_memory_bytes=usage[1],
        )
