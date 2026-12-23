"""
Experimental QEMU COLO Fault Tolerance pairing, failover, and teardown coordinator.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import InvalidRequestError, PlacementRefusedError
from virtbyte_backend.models import FaultTolerancePair, ManagedVm
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.resilience import (
    FaultToleranceEnableRequest,
    FaultToleranceFailoverRequest,
    FaultTolerancePairView,
)
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import require_live
from virtbyte_contracts.agent import CAPABILITY_FAULT_TOLERANCE
from virtbyte_contracts.commands import CommandKind, FtConfigureSpec

__all__ = ["FaultToleranceCoordinator"]


class FaultToleranceCoordinator:
    """
    Orchestrates QEMU COLO lockstep secondary pairing, failover, and removal.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        clock: Clock,
    ) -> None:
        """
        Initialise the fault tolerance coordinator.

        :param session: request database session.
        :param admission: shared VM lock, node freshness and task queue helper.
        :param clock: current UTC clock.
        """
        self._session = session
        self._admission = admission
        self._clock = clock

        self._repo = ResilienceRepository(session)
        self._nodes = NodeRepository(session)
        self._vms = ManagedVmRepository(session)

    async def get_fault_tolerance(self, project_id: UUID, vm_id: UUID) -> FaultTolerancePairView | None:
        """
        Return the Fault Tolerance lockstep pairing for a VM if configured.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :return: The Fault Tolerance lockstep pairing for a VM if configured.
        """
        vm = await self._vms.get(vm_id)
        if vm is None or vm.project_id != project_id:
            return None

        pair = await self._repo.get_ft_pair_for_vm(vm_id)
        return FaultTolerancePairView.model_validate(pair) if pair is not None else None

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
        if not body.experimental_colo:
            raise InvalidRequestError("experimental_colo=true is required to enable QEMU COLO fault tolerance")

        digest = fingerprint(op="vm.ft_enable", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.ft_enable", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        require_live(vm)
        require_current(vm, body.expected_generation)
        primary_node = await self._admission.ready_node(
            vm.node_id, CommandKind.FT_CONFIGURE, CAPABILITY_FAULT_TOLERANCE
        )
        if body.secondary_node_id == vm.node_id:
            raise PlacementRefusedError("fault tolerance secondary node must differ from primary node")

        secondary = await self._admission.ready_node(
            body.secondary_node_id, CommandKind.FT_CONFIGURE, CAPABILITY_FAULT_TOLERANCE
        )
        if secondary.cluster_id != primary_node.cluster_id:
            raise PlacementRefusedError("secondary node must belong to the same cluster")

        pair = await self._upsert_ft_pair(vm, primary_node.cluster_id, secondary.id, body)
        spec = FtConfigureSpec(
            action="enable",
            pair_id=pair.id,
            secondary_node_id=secondary.id,
            secondary_endpoint=secondary.endpoint,
            replication_port=body.replication_port,
            checkpoint_interval_ms=body.checkpoint_interval_ms,
            experimental_colo=True,
        )

        task = await self._admission.queue(vm, primary_node, TaskIntent(CommandKind.FT_CONFIGURE, spec))
        self._admission.record(task, task_request, {"secondary_node_id": str(secondary.id)})
        return TaskAccepted.of(task, replayed=False)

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
        digest = fingerprint(op="vm.ft_failover", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.ft_failover", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        require_live(vm)
        require_current(vm, body.expected_generation)
        pair = await self._repo.get_ft_pair_for_vm(vm.id)
        if pair is None or pair.state == "disabled":
            raise PlacementRefusedError("fault tolerance is not active on this VM")

        secondary = await self._admission.ready_node(
            pair.secondary_node_id, CommandKind.FT_CONFIGURE, CAPABILITY_FAULT_TOLERANCE
        )
        spec = FtConfigureSpec(
            action="failover",
            pair_id=pair.id,
            secondary_node_id=secondary.id,
            secondary_endpoint=secondary.endpoint,
            replication_port=pair.replication_port,
            checkpoint_interval_ms=pair.checkpoint_interval_ms,
            experimental_colo=True,
        )
        task = await self._admission.queue(vm, secondary, TaskIntent(CommandKind.FT_CONFIGURE, spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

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
        digest = fingerprint(op="vm.ft_disable", vm=vm_id)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.ft_disable", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        pair = await self._repo.get_ft_pair_for_vm(vm.id)
        if pair is None:
            raise PlacementRefusedError("fault tolerance is not configured on this VM")

        primary_node = await self._admission.ready_node(
            vm.node_id, CommandKind.FT_CONFIGURE, CAPABILITY_FAULT_TOLERANCE
        )
        secondary = await self._nodes.get(pair.secondary_node_id)
        spec = FtConfigureSpec(
            action="disable",
            pair_id=pair.id,
            secondary_node_id=pair.secondary_node_id,
            secondary_endpoint=secondary.endpoint if secondary else primary_node.endpoint,
            replication_port=pair.replication_port,
            checkpoint_interval_ms=pair.checkpoint_interval_ms,
            experimental_colo=True,
        )

        task = await self._admission.queue(vm, primary_node, TaskIntent(CommandKind.FT_CONFIGURE, spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def _upsert_ft_pair(
        self, vm: ManagedVm, cluster_id: UUID, secondary_node_id: UUID, body: FaultToleranceEnableRequest
    ) -> FaultTolerancePair:
        """
        Create or reset a ``FaultTolerancePair`` record in ``syncing`` state.

        :param vm: protected VM row.
        :param cluster_id: cluster UUID.
        :param secondary_node_id: lockstep secondary node UUID.
        :param body: Fault Tolerance pairing settings.
        """
        now = self._clock()
        pair = await self._repo.get_ft_pair_for_vm(vm.id)
        if pair is None:
            pair = self._repo.add_ft_pair(
                FaultTolerancePair(
                    vm_id=vm.id,
                    project_id=vm.project_id,
                    cluster_id=cluster_id,
                    primary_node_id=vm.node_id,
                    secondary_node_id=secondary_node_id,
                    mode="colo_lockstep",
                    checkpoint_interval_ms=body.checkpoint_interval_ms,
                    replication_port=body.replication_port,
                    state="syncing",
                )
            )
        else:
            pair.primary_node_id = vm.node_id
            pair.secondary_node_id = secondary_node_id
            pair.checkpoint_interval_ms = body.checkpoint_interval_ms
            pair.replication_port = body.replication_port

            pair.state = "syncing"
            pair.error_message = None
            pair.updated_at = now

        await self._session.flush()
        return pair
