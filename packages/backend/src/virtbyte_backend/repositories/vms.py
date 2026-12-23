"""
Managed VMs: their views, locks, reservations, guests and disks.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import ACTIVE_STATUSES, Usage
from virtbyte_backend.domain.list_queries import ManagedVmQuery
from virtbyte_backend.models import DiscoveredVm, ManagedVm, Node, OperationTask, VirtualDisk, VmSnapshot
from virtbyte_backend.models.projections import VmView

__all__ = ["ManagedVmRepository", "VmView"]

ACTIVE = tuple(status.value for status in ACTIVE_STATUSES)


class ManagedVmRepository:
    """
    Queries and writes of the ``managed_vms`` table, the guests seen for it and its disks.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's or worker's database session.
        """
        self._session = session

    async def views(
        self,
        project_id: UUID,
        query: ManagedVmQuery,
    ) -> list[VmView]:
        """
        Return a page of a project's VMs, ordered by id.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's VMs, ordered by id.
        """
        statement = _views(project_id).limit(query.limit)

        if not query.include_deleted:
            statement = statement.where(ManagedVm.deleted_at.is_(None))

        if query.after is not None:
            statement = statement.where(ManagedVm.id > query.after)

        if query.visible_to_user_id is not None:
            owner_filter: ColumnElement[bool] = ManagedVm.owner_user_id == query.visible_to_user_id
            if query.shared_vm_ids:
                owner_filter = or_(owner_filter, ManagedVm.id.in_(query.shared_vm_ids))

            statement = statement.where(owner_filter)

        return await self._attach_tasks(statement)

    async def view(self, project_id: UUID, vm_id: UUID) -> VmView | None:
        """
        Return one VM of a project, or ``None``.

        :param project_id: the project.
        :param vm_id: the VM.
        :return: One VM of a project, or ``None``.
        """
        views = await self._attach_tasks(_views(project_id).where(ManagedVm.id == vm_id))
        return views[0] if views else None

    async def get(self, vm_id: UUID) -> ManagedVm | None:
        """
        Return a VM, whatever its project, or ``None``.

        :param vm_id: the VM.
        :return: A VM, whatever its project, or ``None``.
        """
        return await self._session.get(ManagedVm, vm_id)

    async def lock(self, project_id: UUID, vm_id: UUID) -> ManagedVm | None:
        """
        Return a project's VM and hold its row lock until the transaction ends.

        :param project_id: the project the VM must belong to.
        :param vm_id: the VM.
        :return: A project's VM and hold its row lock until the transaction ends.
        """
        statement = select(ManagedVm).where(ManagedVm.project_id == project_id, ManagedVm.id == vm_id)
        return await self._session.scalar(statement.with_for_update())

    async def add(self, vm: ManagedVm) -> None:
        """
        Insert a VM and assign its id.

        :param vm: the new VM.
        """
        self._session.add(vm)
        await self._session.flush()

    async def usage(self, project_id: UUID) -> Usage:
        """
        Sum what a project's live VMs reserve.

        :param project_id: the project.
        """
        statement = select(
            func.count(),
            func.coalesce(func.sum(ManagedVm.vcpus), 0),
            func.coalesce(func.sum(ManagedVm.memory_bytes), 0),
        ).where(ManagedVm.project_id == project_id, ManagedVm.deleted_at.is_(None))
        count, vcpus, memory = (await self._session.execute(statement)).one()
        return Usage(vms=int(count), vcpus=int(vcpus), memory_bytes=int(memory))

    async def discovered(self, node_id: UUID, libvirt_uuid: UUID) -> DiscoveredVm | None:
        """
        Return the guest a node reported, or ``None``.

        :param node_id: the node.
        :param libvirt_uuid: the guest.
        :return: The guest a node reported, or ``None``.
        """
        statement = select(DiscoveredVm).where(
            DiscoveredVm.node_id == node_id, DiscoveredVm.domain_uuid == libvirt_uuid
        )
        return await self._session.scalar(statement)

    async def find(self, project_id: UUID, vm_id: UUID) -> ManagedVm | None:
        """
        Return a project's VM without locking it, or ``None``.

        :param project_id: the project the VM must belong to.
        :param vm_id: the VM.
        :return: A project's VM without locking it, or ``None``.
        """
        statement = select(ManagedVm).where(ManagedVm.project_id == project_id, ManagedVm.id == vm_id)
        return await self._session.scalar(statement)

    async def guest_state(self, vm: ManagedVm) -> str | None:
        """
        Return the power state the last scan observed for a VM's guest, or ``None`` if unobserved.

        :param vm: the VM.
        :return: The power state the last scan observed for a VM's guest, or ``None`` if unobserved.
        """
        statement = select(DiscoveredVm.state).where(
            DiscoveredVm.node_id == vm.node_id, DiscoveredVm.domain_uuid == vm.libvirt_uuid
        )
        return await self._session.scalar(statement)

    async def guest_states(self, vms: Sequence[ManagedVm]) -> dict[UUID, str]:
        """
        Return observed guest power states keyed by ``vm.id`` in a single query.

        :param vms: managed VMs whose discovered guest states are requested.
        :return: Observed guest power states keyed by ``vm.id`` in a single query.
        """
        if not vms:
            return {}

        domain_uuids = {vm.libvirt_uuid for vm in vms}
        node_ids = {vm.node_id for vm in vms}
        statement = select(DiscoveredVm.node_id, DiscoveredVm.domain_uuid, DiscoveredVm.state).where(
            DiscoveredVm.node_id.in_(node_ids),
            DiscoveredVm.domain_uuid.in_(domain_uuids),
        )

        rows = (await self._session.execute(statement)).all()
        by_key = {(row.node_id, row.domain_uuid): row.state for row in rows}
        return {vm.id: state for vm in vms if (state := by_key.get((vm.node_id, vm.libvirt_uuid))) is not None}

    async def live_on_node(self, node_id: UUID) -> list[ManagedVm]:
        """
        Return a node's managed VMs that are not deleted.

        :param node_id: the node.
        :return: A node's managed VMs that are not deleted.
        """
        statement = select(ManagedVm).where(ManagedVm.node_id == node_id, ManagedVm.deleted_at.is_(None))
        return list((await self._session.scalars(statement)).all())

    async def node_vms_for_reconcile(self, node_id: UUID) -> list[ManagedVm]:
        """
        Return every adopted or deleted VM assigned to ``node_id`` in deterministic order.

        :param node_id: the node.
        :return: Every adopted or deleted VM assigned to ``node_id`` in deterministic order.
        """
        statement = (
            select(ManagedVm)
            .where(ManagedVm.node_id == node_id)
            .where((ManagedVm.adopted.is_(True)) | (ManagedVm.deleted_at.is_not(None)))
            .order_by(ManagedVm.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def active_task_vm_ids(self, vm_ids: list[UUID]) -> set[UUID]:
        """
        Return which VM ids currently have an unfinished durable task.

        :param vm_ids: managed VM ids.
        :return: Which VM ids currently have an unfinished durable task.
        """
        if not vm_ids:
            return set()

        statement = select(OperationTask.vm_id).where(
            OperationTask.vm_id.in_(vm_ids),
            OperationTask.status.in_(ACTIVE),
        )
        return set((await self._session.scalars(statement)).all())

    async def discovered_on_node(self, node_id: UUID) -> list[DiscoveredVm]:
        """
        Return every guest a node reported, managed or not.

        :param node_id: the node.
        :return: Every guest a node reported, managed or not.
        """
        return list((await self._session.scalars(select(DiscoveredVm).where(DiscoveredVm.node_id == node_id))).all())

    async def is_managed(self, libvirt_uuid: UUID) -> bool:
        """
        Tell whether a managed VM in any project owns this guest.

        :param libvirt_uuid: the guest.
        """
        return (
            await self._session.scalar(select(ManagedVm.id).where(ManagedVm.libvirt_uuid == libvirt_uuid)) is not None
        )

    async def owner_on_node(self, node_id: UUID, libvirt_uuid: UUID) -> tuple[UUID, UUID] | None:
        """
        Return ``(vm_id, project_id)`` for a live managed VM placed on ``node_id``, or ``None``.

        :param node_id: the host node UUID.
        :param libvirt_uuid: the domain libvirt UUID.
        :return: ``(vm_id, project_id)`` for a live managed VM placed on ``node_id``, or ``None``.
        """
        statement = select(ManagedVm.id, ManagedVm.project_id).where(
            ManagedVm.node_id == node_id,
            ManagedVm.libvirt_uuid == libvirt_uuid,
            ManagedVm.deleted_at.is_(None),
        )
        row = (await self._session.execute(statement)).first()
        return None if row is None else (row[0], row[1])

    async def disks(self, vm_id: UUID, *, state: str | None = None) -> list[VirtualDisk]:
        """
        Return a VM's disks, all of them or only those in one state.

        :param vm_id: the VM.
        :param state: only disks in this state, or every disk if ``None``.
        :return: A VM's disks, all of them or only those in one state.
        """
        statement = select(VirtualDisk).where(VirtualDisk.vm_id == vm_id)

        if state is not None:
            statement = statement.where(VirtualDisk.state == state)

        return list((await self._session.scalars(statement)).all())

    async def delete_snapshots_of(self, vm_id: UUID) -> None:
        """
        Delete every snapshot record of a VM.

        :param vm_id: the VM.
        """
        await self._session.execute(delete(VmSnapshot).where(VmSnapshot.vm_id == vm_id))

    async def _attach_tasks(self, statement: Select[ManagedVm, Node, DiscoveredVm]) -> list[VmView]:
        """
        Run a VM query and attach each VM's unfinished task.

        :param statement: a query from :func:`_views`.
        """
        rows = (await self._session.execute(statement)).all()
        active = select(OperationTask.vm_id, OperationTask.id).where(
            OperationTask.vm_id.in_([vm.id for vm, _, _ in rows]), OperationTask.status.in_(ACTIVE)
        )
        tasks = {vm_id: task_id for vm_id, task_id in (await self._session.execute(active)).all()}
        return [VmView(vm, node, guest, tasks.get(vm.id)) for vm, node, guest in rows]


def _views(project_id: UUID) -> Select[ManagedVm, Node, DiscoveredVm]:
    """
    Return the query joining a project's VMs with their node and observed guest.

    :param project_id: the project.
    :return: The query joining a project's VMs with their node and observed guest.
    """
    observed = (DiscoveredVm.node_id == ManagedVm.node_id) & (DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid)
    return (
        select(ManagedVm, Node, DiscoveredVm)
        .join(Node, Node.id == ManagedVm.node_id)
        .outerjoin(DiscoveredVm, observed)
        .where(ManagedVm.project_id == project_id)
        .order_by(ManagedVm.id)
    )
