"""
Single-host rolling remediation.
"""

from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.models import Node
from virtbyte_backend.schemas.host_compliance import HostRemediationRequest
from virtbyte_backend.schemas.host_lifecycle import (
    HostEvacuateBody,
    HostEvacuateView,
    HostPatchApplyBody,
    HostPatchRunView,
)
from virtbyte_backend.schemas.nodes import MaintenanceRequest
from virtbyte_backend.services.host_lifecycle import HostLifecycleService
from virtbyte_backend.services.nodes import NodeService
from virtbyte_contracts import VirtbyteError

__all__ = ["HostRemediator"]


class HostRemediator:
    """
    Apply a rolling remediation consistently through the host lifecycle services.
    """

    def __init__(self, lifecycle: HostLifecycleService, nodes: NodeService) -> None:
        """
        Initialise the host operations.

        :param lifecycle: lifecycle service.
        :param nodes: maintenance state service.
        """
        self._lifecycle = lifecycle
        self._nodes = nodes

    async def remediate(
        self, node: Node, body: HostRemediationRequest, audit: AuditContext, *, auto_evacuate: bool
    ) -> dict[str, object]:
        """
        Evacuate, patch and exit maintenance on one node.

        :param node: selected host.
        :param body: remediation options.
        :param audit: acting request.
        :param auto_evacuate: whether to drain the host automatically.
        """
        evacuated_count = 0
        current_version = node.configuration_version
        entered_maintenance = False

        try:
            if auto_evacuate and not node.maintenance:
                evac = await self._evacuate(node, body, audit)
                evacuated_count = len(evac.drained_vms)
                current_version += 1
                entered_maintenance = True

            patch_run = await self._patch(node, body, audit)
            if entered_maintenance and not patch_run.reboot_required:
                await self._nodes.set_maintenance(
                    node.id,
                    MaintenanceRequest.model_construct(enabled=False, reason=None, expected_version=current_version),
                    audit=audit,
                )
        except VirtbyteError as error:
            return {
                "node_id": str(node.id),
                "node_name": node.name,
                "outcome": "failed",
                "detail": str(error),
                "evacuated_vms": evacuated_count,
                "upgraded_packages": 0,
            }

        return {
            "node_id": str(node.id),
            "node_name": node.name,
            "outcome": "remediated" if patch_run.state == "SUCCEEDED" else "failed",
            "detail": patch_run.error or "patched and verified",
            "evacuated_vms": evacuated_count,
            "upgraded_packages": len(patch_run.packages),
        }

    async def _evacuate(self, node: Node, body: HostRemediationRequest, audit: AuditContext) -> HostEvacuateView:
        """
        Put the selected host into maintenance and drain its guests.

        :param node: selected host.
        :param body: remediation options.
        :param audit: acting request.
        """
        request = HostEvacuateBody.model_construct(
            reason=body.reason,
            expected_version=node.configuration_version,
            timeout_seconds=body.timeout_seconds,
            dry_run=False,
            exclude_vm_uuids=[],
        )
        return await self._lifecycle.evacuate(node.id, audit=audit, body=request)

    async def _patch(self, node: Node, body: HostRemediationRequest, audit: AuditContext) -> HostPatchRunView:
        """
        Patch the selected host.

        :param node: selected host.
        :param body: remediation options.
        :param audit: acting request.
        """
        request = HostPatchApplyBody.model_construct(
            stage=body.stage, notes=body.reason, reboot_if_needed=body.reboot_if_needed
        )
        return await self._lifecycle.apply_patches(node.id, audit=audit, body=request)
