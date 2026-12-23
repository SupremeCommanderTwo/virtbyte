"""
Admit snapshot commands for stopped, platform-made VMs.

A snapshot is internal to the VM's qcow2 disks and taken only while the guest is off.
It captures the disks and libvirt's definition, so reverting also restores the size and
hardware the VM had; the platform records that configuration with the snapshot and
reapplies it when the agent confirms a revert. Snapshots share the pool with their
disk and grow it: they are not charged against any quota here.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import UserResourceUsage, fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    ConfirmationError,
    InvalidRequestError,
    NodeUnavailableError,
    QuotaExceededError,
    SnapshotLimitError,
    SnapshotNameTakenError,
    SnapshotNotFoundError,
    SnapshotStateError,
    VmStateError,
)
from virtbyte_backend.models import ManagedVm, Node, Project, VmSnapshot
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.snapshots import SnapshotRepository
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.schemas.snapshots import (
    SnapshotAccepted,
    SnapshotCreate,
    SnapshotDeleteAllResult,
    SnapshotRevert,
    SnapshotView,
)
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import ManagementService, require_live
from virtbyte_backend.services.snapshot_helpers import (
    MAX_PER_VM,
    MIB,
    snapshot_config,
    snapshot_description,
    snapshot_existing,
    snapshot_label,
)
from virtbyte_contracts.agent import CAPABILITY_ONLINE_OPS, CAPABILITY_SNAPSHOT
from virtbyte_contracts.commands import CommandKind, HardwareProfile, SnapshotSpec

__all__ = ["SnapshotService"]


class SnapshotService:
    """
    Creates the durable tasks that take, revert to and delete snapshots.
    """

    def __init__(
        self, session: AsyncSession, admission: Admission, management: ManagementService, clock: Clock
    ) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param admission: VM locks, node readiness, idempotency and task records.
        :param management: stopped-guest, disk layout and capacity checks.
        :param clock: the source of the current time.
        """
        self._snapshots = SnapshotRepository(session)
        self._enterprise = EnterpriseRepository(session)
        self._admission = admission
        self._management = management
        self._clock = clock

    async def list_snapshots(self, project_id: UUID, vm_id: UUID) -> list[SnapshotView]:
        """
        Return a VM's snapshots, oldest first.

        :param project_id: the project the VM must belong to.
        :param vm_id: the VM.
        :return: A VM's snapshots, oldest first.
        """
        return [SnapshotView.of(snapshot) for snapshot in await self._snapshots.of_vm(project_id, vm_id)]

    async def create(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: SnapshotCreate,
        context: OperationContext,
    ) -> SnapshotAccepted:
        """
        Queue an offline or live snapshot of a managed VM.

        :param project_id: the project.
        :param vm_id: the VM.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :raises InvalidRequestError: if parameters are inconsistent or out of bounds.
        :raises SnapshotLimitError: if the VM holds the maximum already.
        :raises SnapshotNameTakenError: if the name is in use.
        :return: The accepted snapshot operation and corresponding task.
        """
        if body.include_memory and not body.live:
            raise InvalidRequestError("include_memory requires live=true")

        label, text = snapshot_label(body.name), snapshot_description(body.description)
        digest = fingerprint(
            vm=vm_id,
            generation=body.expected_generation,
            name=label,
            why=text,
            live=body.live,
            memory=body.include_memory,
            quiesce=body.quiesce,
        )

        project = await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "snapshot.create", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return snapshot_existing(known)

        node = await self._ready(vm, body.expected_generation)
        await self._require_snapshot_state(vm, node, body.live)
        await self._require_room(vm, label)
        await self._require_snapshot_quota(project, vm, body.include_memory)

        layout = await self._management.disk_layout(vm)

        current = await self._snapshots.current_of_vm(vm.id)
        parent_id = current.id if current is not None and current.state == "READY" else None

        snapshot = VmSnapshot(
            project_id=project_id,
            vm_id=vm.id,
            name=label,
            description=text,
            live=body.live,
            include_memory=body.include_memory,
            parent_id=parent_id,
            config=snapshot_config(vm),
        )
        await self._snapshots.add(snapshot)

        spec = SnapshotSpec(
            snapshot_id=snapshot.id,
            live=body.live,
            include_memory=body.include_memory,
            quiesce=body.quiesce,
            **layout.command_fields(),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.SNAPSHOT_CREATE, spec))
        self._admission.record(task, task_request, {"name": label, "live": body.live})
        return SnapshotAccepted.for_snapshot(task, snapshot.id, replayed=False)

    async def revert(
        self,
        vm_ref: VmRef,
        snapshot_id: UUID,
        *,
        body: SnapshotRevert,
        context: OperationContext,
    ) -> SnapshotAccepted:
        """
        Queue a return of the stopped VM to a snapshot.

        Everything written to its disks since is lost, so the snapshot's exact name is
        typed to confirm. The larger of the current and the snapshot's size is reserved
        until the agent confirms.
        :param vm_ref: project-scoped VM identity.

        :param snapshot_id: the snapshot, which must be READY.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :raises ConfirmationError: if the typed name differs.
        :return: The accepted snapshot operation and corresponding task.
        """
        digest = fingerprint(
            vm=vm_ref.vm_id, snap=snapshot_id, generation=body.expected_generation, name=body.confirmation_name
        )
        project = await self._admission.lock_project(vm_ref.project_id)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "snapshot.revert", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return SnapshotAccepted.for_snapshot(known, snapshot_id, replayed=True)

        snapshot = await self._find(vm, snapshot_id)
        if body.confirmation_name != snapshot.name:
            raise ConfirmationError(str(snapshot_id))

        if snapshot.state != "READY":
            raise SnapshotStateError(snapshot.state)

        node = await self._ready(vm, body.expected_generation)
        await self._management.require_stopped(vm)
        target = Configuration(
            vcpus=int(snapshot.config["vcpus"]),
            memory_mib=int(snapshot.config["memory_mib"]),
            hardware=HardwareProfile.model_validate(snapshot.config["hardware"]),
        )
        await self._management.require_room(project, vm, node, target)

        vm.vcpus = max(vm.vcpus, target.vcpus)
        vm.memory_bytes = max(vm.memory_bytes, target.memory_mib * MIB)
        layout = await self._management.disk_layout(vm)
        spec = SnapshotSpec(snapshot_id=snapshot.id, **layout.command_fields())

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.SNAPSHOT_REVERT, spec))
        self._admission.record(task, task_request)
        return SnapshotAccepted.for_snapshot(task, snapshot.id, replayed=False)

    async def delete(
        self,
        vm_ref: VmRef,
        snapshot_id: UUID,
        *,
        expected_generation: int,
        context: OperationContext,
    ) -> SnapshotAccepted:
        """
        Queue deletion of a snapshot; a failed one can be removed too.
        :param vm_ref: project-scoped VM identity.

        :param snapshot_id: the snapshot.
        :param expected_generation: the generation the caller saw.
        :param context: actor, request correlation ID, and idempotency key.
        :raises SnapshotStateError: if it is already being deleted or still being made.
        :return: The accepted snapshot operation and corresponding task.
        """
        digest = fingerprint(vm=vm_ref.vm_id, snap=snapshot_id, generation=expected_generation)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "snapshot.delete", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return SnapshotAccepted.for_snapshot(known, snapshot_id, replayed=True)

        snapshot = await self._find(vm, snapshot_id)
        if snapshot.state not in ("READY", "FAILED"):
            raise SnapshotStateError(snapshot.state)

        node = await self._ready(vm, expected_generation)
        await self._management.require_stopped(vm)
        layout = await self._management.disk_layout(vm)
        spec = SnapshotSpec(snapshot_id=snapshot.id, **layout.command_fields())

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.SNAPSHOT_DELETE, spec))
        snapshot.state = "DELETING"

        self._admission.record(task, task_request)
        return SnapshotAccepted.for_snapshot(task, snapshot.id, replayed=False)

    async def delete_all(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        expected_generation: int,
        context: OperationContext,
    ) -> SnapshotDeleteAllResult:
        """
        Purge ``FAILED`` snapshot rows and queue deletion of the next leaf ``READY`` snapshot.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param expected_generation: VM generation the caller saw.
        :param context: actor, request correlation ID, and idempotency key.
        """
        all_snaps = await self._snapshots.of_vm(project_id, vm_id)
        failed = [snap for snap in all_snaps if snap.state == "FAILED"]
        for snap in failed:
            await self._snapshots.delete(snap)

        ready = [snap for snap in all_snaps if snap.state == "READY"]
        if not ready:
            return SnapshotDeleteAllResult(removed_failed_count=len(failed), remaining_count=0, queued=None)

        parent_ids = {snap.parent_id for snap in ready if snap.parent_id is not None}
        leaves = [snap for snap in reversed(ready) if snap.id not in parent_ids] or [ready[-1]]
        target = leaves[0]
        accepted = await self.delete(
            VmRef(project_id, vm_id), target.id, expected_generation=expected_generation, context=context
        )
        return SnapshotDeleteAllResult(
            removed_failed_count=len(failed),
            remaining_count=max(0, len(ready) - 1),
            queued=accepted,
        )

    async def _require_snapshot_state(self, vm: ManagedVm, node: Node, live: bool) -> None:
        """
        Verify the runtime state and host capability for snapshot creation.

        :param vm: Managed VM.
        :param node: Its enrolled host.
        :param live: Whether an online snapshot was requested.
        :raises NodeUnavailableError: If online operations are unsupported.
        :raises VmStateError: If the guest state does not permit the snapshot.
        :return: None when the state permits creation.
        """
        if not live:
            await self._management.require_stopped(vm)
            return

        if CAPABILITY_ONLINE_OPS not in node.capabilities:
            raise NodeUnavailableError("the agent does not offer online operations")

        if await self._admission.guest_state(vm) != "running":
            raise VmStateError("live snapshots require the guest to be running")

    async def _require_snapshot_quota(self, project: Project, vm: ManagedVm, include_memory: bool) -> None:
        """
        Check both project and personal snapshot storage quotas.

        :param project: Locked owning project.
        :param vm: Managed VM.
        :param include_memory: Whether guest memory is included in the snapshot.
        :raises QuotaExceededError: If the estimated snapshot exceeds the remaining quota.
        :return: None when capacity is available.
        """
        _, _, _, _, used_snap_bytes, _ = await self._enterprise.project_footprint(project.id)
        estimated_snap_bytes = (vm.memory_bytes if include_memory else 0) + (512 << 20)
        if used_snap_bytes + estimated_snap_bytes > project.max_snapshot_bytes:
            raise QuotaExceededError("snapshot_space")

        await self._admission.require_user_quota(
            vm.owner_user_id, project.id, UserResourceUsage(snapshot_bytes=estimated_snap_bytes)
        )

    async def _ready(self, vm: ManagedVm, expected_generation: int) -> Node:
        """
        Check the VM and its node may take a snapshot command now.

        :param vm: the VM, locked.
        :param expected_generation: the generation the caller saw.
        """
        require_live(vm)
        require_current(vm, expected_generation)
        return await self._admission.ready_node(vm.node_id, CommandKind.SNAPSHOT_CREATE, CAPABILITY_SNAPSHOT)

    async def _require_room(self, vm: ManagedVm, label: str) -> None:
        """
        Refuse a duplicate name or a VM that holds too many snapshots.

        :param vm: the VM, locked.
        :param label: the new snapshot's name.
        :raises SnapshotLimitError: if the VM is at its limit.
        :raises SnapshotNameTakenError: if the name is in use.
        """
        if await self._snapshots.count(vm.id) >= MAX_PER_VM:
            raise SnapshotLimitError(str(vm.id))

        if await self._snapshots.name_taken(vm.id, label):
            raise SnapshotNameTakenError(label)

    async def _find(self, vm: ManagedVm, snapshot_id: UUID) -> VmSnapshot:
        """
        Lock one of the VM's snapshots.

        :param vm: the VM.
        :param snapshot_id: the snapshot.
        :raises SnapshotNotFoundError: if the VM has no such snapshot.
        """
        snapshot = await self._snapshots.lock(vm.id, snapshot_id)
        if snapshot is None:
            raise SnapshotNotFoundError(str(snapshot_id))

        return snapshot
