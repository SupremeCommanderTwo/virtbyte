"""
Application service for vSphere-style multi-tier vApp lifecycle, ordering, and power/snapshot orchestration.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.vapps import VappDirection, VappPlanMember, VappPlanStep, build_vapp_plan
from virtbyte_backend.errors import DuplicateError, ExtensionConflictError, InvalidRequestError
from virtbyte_backend.models import ManagedVm, Vapp, VappMember
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.vapps import VappRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.vsphere import (
    VappActionRequest,
    VappCreate,
    VappExecutionResult,
    VappMemberInput,
    VappMemberView,
    VappPlanStepView,
    VappUpdate,
    VappView,
)
from virtbyte_backend.services.vm_dispatch import BulkVmExecution, BulkVmExecutor, BulkVmItem, BulkVmTarget

__all__ = ["VappService"]


class VappService:
    """
    Manages vApp definitions, boot/shutdown tier schedules, and durable orchestrated actions.
    """

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        """
        Initialise vApp repository and clock on the request's database session.

        :param session: active async database session.
        :param clock: UTC clock provider.
        """
        self._clock = clock
        self._vapps = VappRepository(session)
        self._audit = AuditRepository(session)

    async def list_vapps(self, project_id: UUID) -> list[VappView]:
        """
        List all vApps in ``project_id`` along with their ordered member VMs.

        :param project_id: project UUID.
        :return: All vApps in ``project_id`` along with their ordered member VMs.
        """
        vapps = await self._vapps.list_vapps(project_id)
        rows = await self._vapps.list_members_with_vms([v.id for v in vapps])
        members_by_vapp: dict[UUID, list[VappMemberView]] = {}
        for member, vm, observed_state in rows:
            members_by_vapp.setdefault(member.vapp_id, []).append(VappMemberView.of(member, vm, observed_state))

        return [VappView.of(vapp, members_by_vapp.get(vapp.id, [])) for vapp in vapps]

    async def get_vapp(self, project_id: UUID, vapp_id: UUID) -> VappView:
        """
        Return one vApp and its ordered members, or raise ``InvalidRequestError`` if missing.

        :param project_id: owning project UUID.
        :param vapp_id: vApp UUID.
        :return: One vApp and its ordered members, or raise ``InvalidRequestError`` if missing.
        """
        vapp = await self._require_vapp(project_id, vapp_id)
        rows = await self._vapps.list_members_with_vms([vapp.id])
        return VappView.of(vapp, [VappMemberView.of(m, vm, obs) for m, vm, obs in rows])

    async def create_vapp(
        self, project_id: UUID, body: VappCreate, *, owner_user_id: UUID | None, actor: str
    ) -> VappView:
        """
        Create a multi-tier vApp with optional initial VM members.

        :param project_id: project UUID.
        :param body: vApp metadata and tier member configurations.
        :param owner_user_id: creator user UUID, or ``None`` for CLI/local operator.
        :param actor: audit label.
        """
        vms_by_id = await self._validate_members(project_id, body.members)
        vapp = Vapp(
            project_id=project_id,
            owner_user_id=owner_user_id,
            name=body.name.strip(),
            description=body.description.strip(),
            shutdown_action=body.shutdown_action,
        )
        try:
            await self._vapps.add_vapp(vapp)
        except DuplicateError as error:
            raise ExtensionConflictError(f"vApp '{vapp.name}' already exists in this project") from error

        members = self._build_member_rows(vapp.id, body.members)
        if members:
            await self._vapps.replace_members(vapp.id, members)

        self._audit.identity_event(actor=actor, action="vapp.create", user_id=owner_user_id, project_id=project_id)
        member_views = [VappMemberView.of(m, vms_by_id[m.vm_id][0], vms_by_id[m.vm_id][1]) for m in members]
        return VappView.of(vapp, member_views)

    async def update_vapp(self, project_id: UUID, vapp_id: UUID, body: VappUpdate, *, actor: str) -> VappView:
        """
        Update a vApp's metadata and/or replace its ordered tier member list.

        :param project_id: project UUID.
        :param vapp_id: vApp UUID.
        :param body: updated metadata and optional full replacement member list.
        :param actor: audit label.
        """
        vapp = await self._require_vapp(project_id, vapp_id)
        if body.name is not None:
            vapp.name = body.name.strip()

        if body.description is not None:
            vapp.description = body.description.strip()

        if body.shutdown_action is not None:
            vapp.shutdown_action = body.shutdown_action

        vapp.updated_at = self._clock()
        try:
            await self._vapps.flush()
        except DuplicateError as error:
            raise ExtensionConflictError(f"vApp '{vapp.name}' already exists in this project") from error

        if body.members is not None:
            await self._validate_members(project_id, body.members)
            await self._vapps.replace_members(vapp.id, self._build_member_rows(vapp.id, body.members))

        self._audit.identity_event(actor=actor, action="vapp.update", project_id=project_id)
        return await self.get_vapp(project_id, vapp.id)

    async def delete_vapp(self, project_id: UUID, vapp_id: UUID, *, actor: str) -> None:
        """
        Remove a vApp definition without deleting its member virtual machines.

        :param project_id: project UUID.
        :param vapp_id: vApp UUID.
        :param actor: audit label.
        """
        vapp = await self._require_vapp(project_id, vapp_id)
        await self._vapps.delete_vapp(vapp)
        self._audit.identity_event(actor=actor, action="vapp.delete", project_id=project_id)

    async def preview_plan(
        self, project_id: UUID, vapp_id: UUID, *, direction: VappDirection
    ) -> list[VappPlanStepView]:
        """
        Build the ordered execution plan for starting, stopping, or snapshotting ``vapp_id``.

        :param project_id: project UUID.
        :param vapp_id: vApp UUID.
        :param direction: orchestration direction.
        :return: The ordered execution plan for starting, stopping, or snapshotting ``vapp_id``.
        """
        vapp = await self._require_vapp(project_id, vapp_id)
        rows = await self._vapps.list_members_with_vms([vapp.id])
        return [VappPlanStepView.of(step) for step in self._plan_for_rows(vapp, rows, direction=direction)]

    async def execute_action(
        self,
        target: BulkVmTarget,
        *,
        direction: VappDirection,
        body: VappActionRequest,
        executor: BulkVmExecutor,
    ) -> tuple[VappExecutionResult, list[TaskAccepted]]:
        """
        Queue durable ordered tasks across vApp tiers respecting per-VM permissions and delays.

        :param direction: ``start``, ``stop``, or ``snapshot``.
        :param target: group identity and authenticated request.
        :param body: optional reason / snapshot prefix overrides.
        :param executor: bulk VM admission.

        """
        project_id = target.project_id
        vapp_id = target.id

        vapp = await self._require_vapp(project_id, vapp_id)
        rows = await self._vapps.list_members_with_vms([vapp.id])
        vm_map = {vm.id: (vm, observed_state) for _, vm, observed_state in rows}
        steps = self._plan_for_rows(vapp, rows, direction=direction)

        items: list[BulkVmItem] = []
        for step in steps:
            entry = vm_map.get(step.vm_id)
            if entry is None:
                continue

            vm, observed_state = entry
            items.append(
                BulkVmItem(
                    vm,
                    observed_state=observed_state,
                    operation=step.operation,
                    delay_seconds=step.cumulative_delay_seconds,
                    snapshot_description=f"vApp tier {step.boot_order} snapshot",
                    key=f"{target.context.key}:{vapp.id}:{direction}:{vm.id}",
                )
            )

        queued, skipped = await executor.execute(
            project_id,
            items,
            BulkVmExecution(
                principal=target.principal,
                audit=target.context,
                now=self._clock(),
                reason=body.reason,
                snapshot_prefix=body.snapshot_name_prefix,
            ),
        )

        self._audit.identity_event(
            actor=target.context.actor,
            action=f"vapp.{direction}",
            user_id=target.principal.user_id,
            project_id=project_id,
        )
        res = VappExecutionResult(
            vapp_id=vapp.id,
            vapp_name=vapp.name,
            direction=direction,
            plan=[VappPlanStepView.of(step) for step in steps],
            queued=queued,
            skipped=skipped,
        )
        return res, queued

    async def _require_vapp(self, project_id: UUID, vapp_id: UUID) -> Vapp:
        """
        Load a vApp inside ``project_id`` or raise ``InvalidRequestError``.

        :param project_id: project UUID.
        :param vapp_id: vApp UUID.
        :return: A vApp inside ``project_id`` or raise ``InvalidRequestError``.
        """
        vapp = await self._vapps.get_vapp(project_id, vapp_id)
        if vapp is None:
            raise InvalidRequestError("vApp not found")

        return vapp

    async def _validate_members(
        self, project_id: UUID, members: list[VappMemberInput]
    ) -> dict[UUID, tuple[ManagedVm, str]]:
        """
        Verify every referenced VM exists in ``project_id``, is not deleted, and appears once.

        :param project_id: project UUID.
        :param members: submitted member specifications.
        """
        vm_ids = [item.vm_id for item in members]
        if len(set(vm_ids)) != len(vm_ids):
            raise InvalidRequestError("each VM may appear at most once in a vApp")

        vms_by_id = await self._vapps.project_vms_by_ids(project_id, vm_ids)
        missing = [str(vm_id) for vm_id in vm_ids if vm_id not in vms_by_id]
        if missing:
            raise InvalidRequestError(f"unknown or deleted project VMs: {', '.join(missing)}")

        return vms_by_id

    @staticmethod
    def _build_member_rows(vapp_id: UUID, inputs: list[VappMemberInput]) -> list[VappMember]:
        """
        Construct ordered ``VappMember`` ORM objects from input specifications.

        :param vapp_id: owning vApp UUID.
        :param inputs: member tier specs.
        """
        return [
            VappMember(
                vapp_id=vapp_id,
                vm_id=item.vm_id,
                boot_order=item.boot_order,
                start_delay_seconds=item.start_delay_seconds,
                stop_delay_seconds=item.stop_delay_seconds,
                wait_for_guest=item.wait_for_guest,
                startup_action=item.startup_action,
            )
            for item in sorted(inputs, key=lambda i: i.boot_order)
        ]

    @staticmethod
    def _plan_for_rows(
        vapp: Vapp, rows: list[tuple[VappMember, ManagedVm, str]], *, direction: VappDirection
    ) -> list[VappPlanStep]:
        """
        Map ORM rows into domain ``VappPlanMember`` specs and compute the ordered execution plan.

        :param vapp: vApp ORM row.
        :param rows: joined member, VM, and observed state tuples.
        :param direction: orchestration direction.
        """
        specs = [
            VappPlanMember(
                vm_id=vm.id,
                vm_name=vm.display_name or vm.name,
                boot_order=m.boot_order,
                start_delay_seconds=m.start_delay_seconds,
                stop_delay_seconds=m.stop_delay_seconds,
                wait_for_guest=m.wait_for_guest,
                startup_action=m.startup_action,
            )
            for m, vm, _ in rows
        ]
        return build_vapp_plan(specs, direction=direction, shutdown_action=vapp.shutdown_action)
