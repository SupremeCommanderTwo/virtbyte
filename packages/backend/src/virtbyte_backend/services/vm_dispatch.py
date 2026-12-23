"""
Shared RBAC guard and savepoint-isolated dispatcher for folder, tag and multi-tier vApp VM operations.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.bulk_vm import BulkVmOperation, required_permission
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.domain.task_intent import PowerAction
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import InvalidRequestError, NotAuthorizedError
from virtbyte_backend.models import ManagedVm
from virtbyte_backend.repositories.tags import TagRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.management import ForceStopRequest
from virtbyte_backend.schemas.snapshots import SnapshotCreate
from virtbyte_backend.schemas.vsphere import BulkActionSkippedItem
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.snapshots import SnapshotService
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.commands import CommandKind

__all__ = [
    "BulkVmExecution",
    "BulkVmExecutor",
    "BulkVmItem",
    "BulkVmTarget",
    "can_access_vm",
    "verify_tag_target_access",
]


async def verify_tag_target_access(
    tags: TagRepository,
    resource: ResourceRef,
    *,
    principal: Principal,
    projects: ProjectService,
) -> UUID | None:
    """
    Verify target object exists and caller may tag it, returning owning ``project_id`` or ``None``.

    :param tags: tag repository for vApp lookup.
    :param resource: project-scoped target identity.
    :param principal: authenticated caller.
    :param projects: project RBAC helper.
    """
    if resource.kind == "vm":
        await projects.require_resource_permission(
            principal, resource, ResourcePermission("vm.operate", missing_as_forbidden=True)
        )
        return resource.project_id

    if resource.kind == "disk":
        await projects.require_resource_permission(
            principal, resource, ResourcePermission("disk.manage", missing_as_forbidden=True)
        )
        return resource.project_id

    if resource.kind == "vapp":
        if await tags.find_vapp(resource.project_id, resource.id) is None:
            raise InvalidRequestError("target vApp not found in this project")

        await projects.require_capability(principal, resource.project_id, "vm.operate")
        return resource.project_id

    if not principal.platform_admin:
        raise NotAuthorizedError(f"tagging '{resource.kind}' resources requires platform admin authority")

    return None


async def can_access_vm(
    projects: ProjectService,
    principal: Principal,
    resource: ResourceRef,
    access: ResourcePermission,
) -> bool:
    """
    Return whether the caller has the requested access to the project-scoped VM.

    :param projects: project RBAC helper.
    :param principal: authenticated caller.
    :param resource: project-scoped VM identity.
    :param access: requested permission and ownership facts.
    :return: Whether the caller has the requested access to the project-scoped VM.
    """
    try:
        await projects.require_resource_permission(principal, resource, access)
    except VirtbyteError:
        return False

    return True


@dataclass(frozen=True, slots=True)
class BulkVmTarget:
    """
    Project-scoped group of VMs and authenticated request identity.
    """

    project_id: UUID
    id: UUID
    principal: Principal
    context: OperationContext


@dataclass(frozen=True, slots=True)
class BulkVmItem:
    """
    One target with its caller-specific scheduling and idempotency inputs.
    """

    vm: ManagedVm
    observed_state: str
    operation: BulkVmOperation
    snapshot_description: str
    key: str
    delay_seconds: int = 0


@dataclass(frozen=True, slots=True)
class BulkVmExecution:
    """
    Shared caller identity and scheduling options for one batch.
    """

    principal: Principal
    audit: AuditContext
    now: datetime
    reason: str
    snapshot_prefix: str


@dataclass(slots=True)
class BulkVmExecutor:
    """
    Check each target and isolate its durable task admission in a savepoint.
    """

    session: AsyncSession
    projects: ProjectService
    compute: ComputeService
    management: ManagementService
    snapshots: SnapshotService

    async def execute(
        self,
        project_id: UUID,
        items: list[BulkVmItem],
        execution: BulkVmExecution,
    ) -> tuple[list[TaskAccepted], list[BulkActionSkippedItem]]:
        """
        Preserve input ordering within accepted and skipped results.

        :param project_id: owning project.
        :param items: ordered targets.
        :param execution: shared caller identity and operation options.
        """
        queued: list[TaskAccepted] = []
        skipped: list[BulkActionSkippedItem] = []
        for item in items:
            result = await self._one(project_id, item, execution)
            if isinstance(result, TaskAccepted):
                queued.append(result)
            else:
                skipped.append(result)

        return queued, skipped

    async def _one(
        self,
        project_id: UUID,
        item: BulkVmItem,
        execution: BulkVmExecution,
    ) -> TaskAccepted | BulkActionSkippedItem:
        """
        Resolve one target and convert a rolled-back admission into a skip.

        :param project_id: target project.
        :param item: planned operation.
        :param execution: shared caller identity and operation options.
        :return: One target and convert a rolled-back admission into a skip.
        """
        vm = item.vm
        vm_id = vm.id
        label = vm.display_name or vm.name
        permission = required_permission(item.operation)

        allowed = await can_access_vm(
            self.projects,
            execution.principal,
            ResourceRef(project_id, "vm", vm.id),
            ResourcePermission(permission, owner_user_id=vm.owner_user_id, owner_known=True),
        )
        if not allowed:
            return BulkActionSkippedItem(vm_id=vm_id, vm_name=label, reason=f"missing {permission}")

        try:
            async with self.session.begin_nested():
                return await self._dispatch(project_id, item, execution)
        except VirtbyteError as error:
            return BulkActionSkippedItem(vm_id=vm_id, vm_name=label, reason=str(error))

    async def _dispatch(
        self,
        project_id: UUID,
        item: BulkVmItem,
        execution: BulkVmExecution,
    ) -> TaskAccepted:
        """
        Admit the specific VM operation within the caller's savepoint.

        :param project_id: target project.
        :param item: planned operation.
        :param execution: shared caller identity and operation options.
        :return: The accepted task, including its replay status.
        """
        vm = item.vm
        vm_id = vm.id

        if item.operation in ("start", "shutdown"):
            return await self.compute.request_action(
                VmRef(project_id, vm_id),
                PowerAction(CommandKind(item.operation), vm.generation, item.delay_seconds),
                context=OperationContext(execution.audit.actor, execution.audit.request_id, item.key),
            )

        if item.operation == "force_stop":
            return await self.management.force_stop(
                VmRef(project_id, vm_id),
                body=ForceStopRequest.model_construct(expected_generation=vm.generation, reason=execution.reason),
                context=OperationContext(execution.audit.actor, execution.audit.request_id, item.key),
                delay_seconds=item.delay_seconds,
            )

        return await self.snapshots.create(
            project_id,
            vm_id,
            body=SnapshotCreate.model_construct(
                name=f"{execution.snapshot_prefix}-{vm.name[:32]}-{int(execution.now.timestamp())}",
                description=item.snapshot_description,
                expected_generation=vm.generation,
                live=item.observed_state == "running",
            ),
            context=OperationContext(execution.audit.actor, execution.audit.request_id, item.key),
        )
