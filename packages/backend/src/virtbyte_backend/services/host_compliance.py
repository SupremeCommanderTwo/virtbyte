"""
Application service for vLCM-style cluster host compliance evaluation and rolling sequential remediation.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, status_of
from virtbyte_backend.domain.host_compliance import (
    HostBaseline,
    HostComplianceInput,
    HostDriftResult,
    evaluate_host_compliance,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import ClusterNotFoundError
from virtbyte_backend.models import HostComplianceProfile, HostPatchRun, HostRemediationRun, Node
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.host_compliance import HostComplianceRepository
from virtbyte_backend.schemas.host_compliance import (
    ClusterComplianceReportView,
    HostComplianceProfileUpdate,
    HostComplianceProfileView,
    HostDriftView,
    HostRemediationRequest,
    HostRemediationRunView,
)
from virtbyte_backend.services.host_remediation import HostRemediator

__all__ = ["HostComplianceService"]


@dataclass(frozen=True, slots=True)
class HostInventory:
    """
    Observed host patch state and active storage and networking resources.
    """

    check: HostPatchRun | None
    pools: set[str]
    networks: set[str]


class HostComplianceService:
    """
    Manages cluster baseline profiles, compliance scans, and safe one-node-at-a-time rolling remediation.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Initialise compliance and cluster repositories.

        :param session: request async database session.
        :param policy: node freshness policy.
        :param clock: UTC clock provider.
        """
        self._policy = policy
        self._clock = clock
        self._clusters = ClusterRepository(session)
        self._compliance = HostComplianceRepository(session)
        self._audit = AuditRepository(session)

    async def get_profile(self, cluster_id: UUID) -> HostComplianceProfileView:
        """
        Return the compliance baseline for ``cluster_id`` (with defaults when unconfigured).

        :param cluster_id: cluster UUID.
        :return: The compliance baseline for ``cluster_id`` (with defaults when unconfigured).
        """
        await self._require_cluster(cluster_id)
        profile = await self._compliance.get_profile(cluster_id)
        return HostComplianceProfileView.of(cluster_id, profile)

    async def upsert_profile(
        self, cluster_id: UUID, body: HostComplianceProfileUpdate, *, audit: AuditContext
    ) -> HostComplianceProfileView:
        """
        Create or update the desired host compliance baseline for ``cluster_id``.

        :param cluster_id: cluster UUID.
        :param body: desired pool, network, KVM, capability, and patch rules.
        :param audit: actor and request correlation ID.

        """
        await self._require_cluster(cluster_id)
        profile = await self._compliance.get_profile(cluster_id)
        now = self._clock()
        if profile is None:
            profile = HostComplianceProfile(cluster_id=cluster_id)

        profile.require_kvm = body.require_kvm
        profile.required_pools = sorted({p.strip() for p in body.required_pools if p.strip()})
        profile.required_networks = sorted({n.strip() for n in body.required_networks if n.strip()})
        profile.required_capabilities = sorted({c.strip() for c in body.required_capabilities if c.strip()})

        profile.max_pending_security_patches = body.max_pending_security_patches
        profile.auto_evacuate = body.auto_evacuate
        profile.updated_at = now
        await self._compliance.save_profile(profile)

        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id),
            "cluster.compliance_profile.update",
            audit,
            {"required_pools": profile.required_pools, "required_networks": profile.required_networks},
        )
        return HostComplianceProfileView.of(cluster_id, profile)

    async def scan_cluster(self, cluster_id: UUID) -> ClusterComplianceReportView:
        """
        Evaluate every non-revoked node in ``cluster_id`` against the configured baseline.

        :param cluster_id: cluster UUID.
        """
        await self._require_cluster(cluster_id)
        profile = await self._compliance.get_profile(cluster_id)
        profile_view = HostComplianceProfileView.of(cluster_id, profile)
        nodes = await self._compliance.cluster_nodes(cluster_id)
        node_ids = [n.id for n in nodes]

        pools_by_node = await self._compliance.active_pool_names_by_node(node_ids)
        nets_by_node = await self._compliance.active_network_names_by_node(node_ids)
        checks_by_node = await self._compliance.latest_patch_checks(node_ids)
        baseline = self._to_baseline(profile_view)

        now = self._clock()
        node_views = [
            self._scan_host(
                node,
                baseline,
                now,
                HostInventory(
                    checks_by_node.get(node.id), pools_by_node.get(node.id, set()), nets_by_node.get(node.id, set())
                ),
            )
            for node in nodes
        ]

        compliant_count = sum(1 for item in node_views if item.compliant)
        return ClusterComplianceReportView(
            cluster_id=cluster_id,
            profile=profile_view,
            compliant_count=compliant_count,
            drifted_count=len(node_views) - compliant_count,
            nodes=node_views,
        )

    async def list_remediation_runs(self, cluster_id: UUID) -> list[HostRemediationRunView]:
        """
        List recent rolling remediation runs executed on ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: The list of recent rolling remediation runs executed on ``cluster_id``.
        """
        await self._require_cluster(cluster_id)
        return [HostRemediationRunView.of(run) for run in await self._compliance.list_remediation_runs(cluster_id)]

    async def remediate_cluster(
        self,
        cluster_id: UUID,
        body: HostRemediationRequest,
        *,
        remediator: HostRemediator,
        audit: AuditContext,
    ) -> HostRemediationRunView:
        """
        Sequentially remediate drifted cluster nodes: check -> evacuate -> patch -> exit maintenance.

        Stops immediately if a node fails evacuation so remaining cluster capacity stays intact.

        :param cluster_id: cluster UUID.
        :param body: remediation parameters.
        :param remediator: coordinator for single-host remediation.
        :param audit: actor and request correlation ID.

        """
        report = await self.scan_cluster(cluster_id)
        cluster_nodes = {n.id: n for n in await self._compliance.cluster_nodes(cluster_id)}
        targets = [
            item
            for item in report.nodes
            if (body.node_ids is None or item.node_id in body.node_ids) and not item.compliant
        ]

        results: list[dict[str, object]] = []
        remediated = 0
        failed = 0

        for item in targets:
            node = cluster_nodes.get(item.node_id)
            if node is None:
                continue

            outcome = await remediator.remediate(node, body, audit, auto_evacuate=report.profile.auto_evacuate)
            results.append(outcome)
            if outcome["outcome"] == "remediated":
                remediated += 1
            elif outcome["outcome"] == "failed":
                failed += 1
                break

        status = "SUCCEEDED"
        if failed:
            status = "PARTIAL" if remediated else "FAILED"

        run = HostRemediationRun(
            cluster_id=cluster_id,
            actor=audit.actor,
            status=status,
            nodes_total=len(targets),
            nodes_remediated=remediated,
            nodes_failed=failed,
            results=results,
        )
        await self._compliance.add_remediation_run(run)
        self._audit.management(
            ManagementAuditTarget(cluster_id=cluster_id),
            "cluster.remediate",
            audit,
            {"status": status, "remediated": remediated, "failed": failed},
        )
        return HostRemediationRunView.of(run)

    def _scan_host(
        self,
        node: Node,
        baseline: HostBaseline,
        now: datetime,
        inventory: HostInventory,
    ) -> HostDriftView:
        """
        Compare one node's observed state to the cluster compliance baseline.

        :param node: observed host.
        :param baseline: configured baseline.
        :param now: observation evaluation time.
        :param inventory: latest patch, storage and network observations.
        """
        check = inventory.check
        sec_count = sum(1 for p in (check.packages if check else []) if p.get("security"))
        degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)
        node_status = str(status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), now, self._policy))

        drift = evaluate_host_compliance(
            baseline,
            HostComplianceInput(
                node_id=node.id,
                node_name=node.name,
                status=node_status,
                maintenance=node.maintenance,
                kvm_accessible=bool(node.capabilities or []),
                active_pools=inventory.pools,
                active_networks=inventory.networks,
                capabilities=node.capabilities or [],
                pending_security_patches=sec_count,
                patch_check_known=check is not None,
            ),
        )
        return self._drift_view(node_status, node.maintenance, sec_count, drift)

    async def _require_cluster(self, cluster_id: UUID) -> None:
        """
        Verify ``cluster_id`` exists or raise ``ClusterNotFoundError``.

        :param cluster_id: cluster UUID.
        """
        if await self._clusters.get(cluster_id) is None:
            raise ClusterNotFoundError(str(cluster_id))

    @staticmethod
    def _to_baseline(view: HostComplianceProfileView) -> HostBaseline:
        """
        Convert a ``HostComplianceProfileView`` into the pure domain ``HostBaseline``.

        :param view: profile view model.
        """
        return HostBaseline(
            require_kvm=view.require_kvm,
            required_pools=tuple(view.required_pools),
            required_networks=tuple(view.required_networks),
            required_capabilities=tuple(view.required_capabilities),
            max_pending_security_patches=view.max_pending_security_patches,
        )

    @staticmethod
    def _drift_view(status: str, maintenance: bool, pending_sec: int, drift: HostDriftResult) -> HostDriftView:
        """
        Convert domain ``HostDriftResult`` into API ``HostDriftView``.

        :param status: node status string.
        :param maintenance: whether node is in maintenance mode.
        :param pending_sec: count of pending security updates.
        :param drift: pure domain compliance verdict.
        """
        return HostDriftView(
            node_id=drift.node_id,
            node_name=drift.node_name,
            status=status,
            maintenance=maintenance,
            compliant=drift.compliant,
            needs_patching=drift.needs_patching,
            pending_security_patches=pending_sec,
            drift_reasons=list(drift.drift_reasons),
        )
