"""
Host lifecycle service: maintenance evacuation (drain) and package patch orchestration.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import InvalidRequestError, NodeNotFoundError, NodeUnavailableError
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import HostPatchRun, Node
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.host_ops import HostOpsRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.host_lifecycle import (
    HostEvacuateBody,
    HostEvacuateView,
    HostPatchApplyBody,
    HostPatchCheckView,
    HostPatchRunView,
)
from virtbyte_backend.schemas.nodes import MaintenanceRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.host_evacuation import EvacuationCoordinator
from virtbyte_backend.services.nodes import NodeService
from virtbyte_contracts.agent import CAPABILITY_HOST_LIFECYCLE
from virtbyte_contracts.host_lifecycle import HostEvacuateRequest, HostEvacuateResult, HostPatchApplySpec

__all__ = ["HostLifecycleService"]


class HostLifecycleService:
    """
    Orchestrates real host evacuation on maintenance entry and host patch checks/application.
    """

    # layout-parameters: Host lifecycle requires transaction, admission, node state, agent and clock.
    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        nodes: NodeService,
        agents: AgentClient | None,
        clock: Clock,
    ) -> None:
        """
        Initialise the host lifecycle service.

        :param session: request database session.
        :param admission: node freshness and readiness helpers.
        :param nodes: node maintenance management service.
        :param agents: mTLS client for talking to host agents, if configured.
        :param clock: current UTC clock.
        """
        self._session = session
        self._nodes_repo = NodeRepository(session)
        self._host_ops = HostOpsRepository(session)
        self._audit = AuditRepository(session)

        self._admission = admission
        self._nodes = nodes
        self._agents = agents
        self._clock = clock

    async def set_maintenance(self, node_id: UUID, body: MaintenanceRequest, audit: AuditContext) -> Node:
        """
        Record maintenance intent for the host lifecycle workflow.

        :param node_id: host node.
        :param body: desired maintenance state.
        :param audit: acting request.
        """
        return await self._nodes.set_maintenance(node_id, body, audit=audit)

    async def evacuate(
        self,
        node_id: UUID,
        *,
        body: HostEvacuateBody,
        audit: AuditContext,
    ) -> HostEvacuateView:
        """
        Place a node in maintenance mode, live-migrate eligible guests, and drain remaining guests.

        :param node_id: node to evacuate.
        :param body: the requested operation parameters.
        :param audit: actor and request correlation ID.

        """
        node = await self._require_capable(node_id)
        agent = self._require_agent()
        if not body.dry_run:
            await self.set_maintenance(
                node_id,
                MaintenanceRequest.model_construct(
                    enabled=True, reason=body.reason, expected_version=body.expected_version
                ),
                audit=audit,
            )

        coordinator = EvacuationCoordinator(self._session, self._admission, self._agents, self._clock)
        batch = await coordinator.prepare(node, body, audit)
        if body.strategy == "migrate" and not body.dry_run:
            result = HostEvacuateResult(
                drained_vms=[],
                remaining_running=batch.remaining_managed_uuids,
                maintenance_ready=not batch.remaining_managed_uuids,
            )
        else:
            merged_exclusions = list(dict.fromkeys([*body.exclude_vm_uuids, *batch.migrated_libvirt_uuids]))
            spec = HostEvacuateRequest(
                dry_run=body.dry_run,
                timeout_seconds=body.timeout_seconds,
                exclude_vm_uuids=merged_exclusions,
            )
            try:
                result = await agent.evacuate_host(node.endpoint, pin=node.certificate_sha256, spec=spec)
            except AgentError as error:
                raise NodeUnavailableError(str(error)) from error

        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            "node.evacuate",
            audit,
            {
                "dry_run": body.dry_run,
                "strategy": body.strategy,
                "migrated_vms": len(batch.migrated_vm_ids),
                "drained_vms": len(result.drained_vms),
                "remaining_running": len(result.remaining_running),
                "maintenance_ready": result.maintenance_ready,
            },
        )
        return HostEvacuateView(
            node_id=node.id,
            maintenance=node.maintenance or not body.dry_run,
            drained_vms=list(result.drained_vms),
            remaining_running=list(result.remaining_running),
            maintenance_ready=result.maintenance_ready,
            migrated_vms=batch.migrated_vm_ids,
            migration_task_ids=batch.migration_task_ids,
            planned_moves=batch.planned_moves,
        )

    async def check_patches(self, node_id: UUID, *, audit: AuditContext) -> HostPatchCheckView:
        """
        Query a node agent for hypervisor/kernel patch status and record an audit run.

        :param node_id: node to inspect.
        :param audit: actor and request correlation ID.

        """
        node = await self._require_capable(node_id)
        agent = self._require_agent()

        try:
            info = await agent.get_host_patches(node.endpoint, pin=node.certificate_sha256)
        except AgentError as error:
            run = HostPatchRun(
                node_id=node.id,
                actor=audit.actor,
                action="check",
                state="FAILED",
                error=str(error),
                created_at=self._clock(),
            )
            await self._host_ops.add_patch_run(run)
            raise NodeUnavailableError(str(error)) from error

        run = HostPatchRun(
            node_id=node.id,
            actor=audit.actor,
            action="check",
            state="SUCCEEDED",
            reboot_required=info.reboot_required,
            packages=[
                {
                    "kernel_release": info.kernel_release,
                    "driver": info.driver,
                    "libvirt_version": info.libvirt_version,
                    "hypervisor_version": info.hypervisor_version,
                }
            ],
            created_at=self._clock(),
        )
        await self._host_ops.add_patch_run(run)
        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            "node.patch_check",
            audit,
            {"kernel": info.kernel_release, "reboot_required": info.reboot_required},
        )
        return HostPatchCheckView.of(node.id, run, info)

    async def apply_patches(
        self,
        node_id: UUID,
        *,
        body: HostPatchApplyBody,
        audit: AuditContext,
    ) -> HostPatchRunView:
        """
        Verify, stage or complete patch orchestration on a node in maintenance mode.

        :param node_id: target host node.
        :param body: the requested operation parameters.
        :param audit: actor and request correlation ID.

        """
        node = await self._require_capable(node_id)
        if not node.maintenance:
            raise InvalidRequestError("host must be placed in maintenance before applying patches")

        agent = self._require_agent()
        spec = HostPatchApplySpec(stage=body.stage, notes=body.notes, reboot_if_needed=body.reboot_if_needed)
        try:
            result = await agent.apply_host_patches(node.endpoint, pin=node.certificate_sha256, spec=spec)
        except AgentError as error:
            run = HostPatchRun(
                node_id=node.id,
                actor=audit.actor,
                action="apply",
                state="FAILED",
                error=str(error),
                created_at=self._clock(),
            )
            await self._host_ops.add_patch_run(run)
            raise NodeUnavailableError(str(error)) from error

        succeeded = result.status in ("ok", "ready", "staged", "completed", "verified")
        run = HostPatchRun(
            node_id=node.id,
            actor=audit.actor,
            action="apply",
            state="SUCCEEDED" if succeeded else "FAILED",
            reboot_required=result.reboot_required,
            packages=[
                {
                    "stage": result.stage,
                    "status": result.status,
                    "kernel_release": result.kernel_release,
                    "libvirt_version": result.libvirt_version,
                    "hypervisor_version": result.hypervisor_version,
                    "message": result.message,
                }
            ],
            error=None if succeeded else result.message,
            created_at=self._clock(),
        )
        await self._host_ops.add_patch_run(run)
        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            "node.patch_apply",
            audit,
            {"stage": result.stage, "status": result.status, "reboot_required": result.reboot_required},
        )
        return HostPatchRunView.of(run)

    async def list_patch_runs(self, node_id: UUID) -> list[HostPatchRunView]:
        """
        Return recent host patch runs recorded for a node.

        :param node_id: node id.
        :return: Recent host patch runs recorded for a node.
        """
        node = await self._nodes_repo.get(node_id)
        if node is None:
            raise NodeNotFoundError(str(node_id))

        return [HostPatchRunView.of(run) for run in await self._host_ops.list_patch_runs(node_id)]

    async def _require_capable(self, node_id: UUID) -> Node:
        """
        Verify a node exists, is active, is fresh, and advertises host-lifecycle capability.

        :param node_id: node id.
        """
        node = await self._nodes_repo.get(node_id)
        if node is None:
            raise NodeNotFoundError(str(node_id))

        if node.revoked or CAPABILITY_HOST_LIFECYCLE not in node.capabilities:
            raise NodeUnavailableError("node does not support host lifecycle operations")

        self._admission.require_fresh(node)
        return node

    def _require_agent(self) -> AgentClient:
        """
        Ensure an mTLS ``AgentClient`` is configured.
        """
        if self._agents is None:
            raise NodeUnavailableError("agent client is not configured")

        return self._agents
