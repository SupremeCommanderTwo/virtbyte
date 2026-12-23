"""
Storage repository queries and mutations for pools, networks, ports, disks, fences, and attachments.
"""

from uuid import UUID

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.list_queries import AttachableDiskQuery, DiskQuery
from virtbyte_backend.models import (
    DiskAttachment,
    ManagedVm,
    Network,
    NetworkPort,
    OperationTask,
    RetainedDiskFence,
    RetentionReceipt,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.filters import contains_text
from virtbyte_backend.repositories.storage.records import (
    ACTIVE_ATTACHMENT_STATES,
    ATTACHABLE_ROLES,
    BLOCKING_CLEANUP_STATUSES,
    AttachmentTransition,
    DiskRecord,
    active_attachments_for_disks,
    disk_visibility_filter,
    existing_fences,
    hydrate_disk_records,
)

__all__ = ["StorageRepository"]


class StorageRepository:
    """
    Queries and writes of ``storage_pools``, ``networks``, ``network_ports``,
    ``virtual_disks``, ``retained_disk_fences``, ``disk_attachments`` and ``retention_receipts``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's database session.
        """
        self._session = session

    async def pool(self, pool_id: UUID) -> StoragePool | None:
        """
        Return a storage pool, or ``None``.

        :param pool_id: the pool.
        :return: A storage pool, or ``None``.
        """
        return await self._session.get(StoragePool, pool_id)

    async def network(self, network_id: UUID) -> Network | None:
        """
        Return a network, or ``None``.

        :param network_id: the network.
        :return: A network, or ``None``.
        """
        return await self._session.get(Network, network_id)

    async def reserved_bytes(self, pool_id: UUID) -> int:
        """
        Sum the capacity reserved on a pool by disks that are not released.

        :param pool_id: the pool.
        """
        statement = select(func.coalesce(func.sum(VirtualDisk.capacity_bytes), 0)).where(
            VirtualDisk.pool_id == pool_id, VirtualDisk.state != "RELEASED"
        )
        return int(await self._session.scalar(statement) or 0)

    async def mac_taken(self, mac: str) -> bool:
        """
        Tell whether a port already uses this MAC address.

        :param mac: the address.
        """
        return await self._session.scalar(select(NetworkPort.id).where(NetworkPort.mac == mac)) is not None

    async def vm_ports(self, vm_id: UUID) -> list[NetworkPort]:
        """
        Return all network ports of a VM ordered by ascending slot (slot 0 is primary).

        :param vm_id: the VM.
        :return: All network ports of a VM ordered by ascending slot (slot 0 is primary).
        """
        statement = select(NetworkPort).where(NetworkPort.vm_id == vm_id).order_by(NetworkPort.slot)
        return list((await self._session.scalars(statement)).all())

    def add_ports(self, ports: list[NetworkPort]) -> None:
        """
        Add multiple network ports to the transaction.

        :param ports: the new ports.
        """
        self._session.add_all(ports)

    async def trim_extra_ports(self, vm_id: UUID, max_slot: int) -> None:
        """
        Delete extra NIC ports above ``max_slot`` once a reconfigure shrinks NIC count.

        :param vm_id: the VM.
        :param max_slot: highest slot index to keep (0 preserves primary port only).
        """
        statement = delete(NetworkPort).where(NetworkPort.vm_id == vm_id, NetworkPort.slot > max_slot)
        await self._session.execute(statement)

    def add_disks(self, disks: list[VirtualDisk]) -> None:
        """
        Add disk reservations to the transaction.

        :param disks: the new disks.
        """
        self._session.add_all(disks)

    async def disk_page(
        self,
        project_id: UUID,
        query: DiskQuery,
    ) -> list[DiskRecord]:
        """
        Return a page of a project's disks with their VMs, ordered by id.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's disks with their VMs, ordered by id.
        """
        owner_filter = disk_visibility_filter(query.visible_to_user_id, query.shared_disk_ids, query.shared_vm_ids)
        statement = (
            select(VirtualDisk, ManagedVm)
            .join(ManagedVm, ManagedVm.id == VirtualDisk.vm_id)
            .where(VirtualDisk.project_id == project_id)
            .order_by(VirtualDisk.id)
            .limit(query.limit)
        )

        if query.after is not None:
            statement = statement.where(VirtualDisk.id > query.after)

        if owner_filter is not None:
            statement = statement.where(owner_filter)

        rows = [(disk, vm) for disk, vm in (await self._session.execute(statement)).all()]
        return await hydrate_disk_records(self._session, rows)

    async def disk_by_id(self, project_id: UUID, disk_id: UUID) -> DiskRecord | None:
        """
        Return one disk of a project with attachment, fence and receipt metadata, or ``None``.

        :param project_id: the project.
        :param disk_id: the disk.
        :return: One disk of a project with attachment, fence and receipt metadata, or ``None``.
        """
        statement = (
            select(VirtualDisk, ManagedVm)
            .join(ManagedVm, ManagedVm.id == VirtualDisk.vm_id)
            .where(VirtualDisk.project_id == project_id, VirtualDisk.id == disk_id)
        )
        row = (await self._session.execute(statement)).first()
        if row is None:
            return None

        hydrated = await hydrate_disk_records(self._session, [(row[0], row[1])])
        return hydrated[0]

    async def attachable_disks_page(
        self,
        project_id: UUID,
        query: AttachableDiskQuery,
    ) -> list[DiskRecord]:
        """
        Return retained platform disks eligible to be attached to another VM.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: Retained platform disks eligible to be attached to another VM.
        """
        attached_elsewhere = exists(
            select(DiskAttachment.id).where(
                DiskAttachment.disk_id == VirtualDisk.id,
                DiskAttachment.state.in_(ACTIVE_ATTACHMENT_STATES),
            )
        )
        cleanup_started = exists(
            select(OperationTask.id).where(
                OperationTask.vm_id == VirtualDisk.origin_vm_id,
                OperationTask.kind == "CLEANUP",
                OperationTask.status.in_(BLOCKING_CLEANUP_STATUSES),
            )
        )

        base = (
            select(VirtualDisk, ManagedVm)
            .join(ManagedVm, ManagedVm.id == VirtualDisk.origin_vm_id)
            .join(StoragePool, StoragePool.id == VirtualDisk.pool_id)
            .where(
                VirtualDisk.project_id == project_id,
                VirtualDisk.state == "RETAINED",
                VirtualDisk.role.in_(ATTACHABLE_ROLES),
                ~attached_elsewhere,
                ~cleanup_started,
            )
            .order_by(VirtualDisk.id)
        )
        owner_filter = disk_visibility_filter(query.visible_to_user_id, query.shared_disk_ids, None)
        statement = base.limit(query.limit)

        if query.node_id is not None:
            statement = statement.where(StoragePool.node_id == query.node_id)

        if query.pool_id is not None:
            statement = statement.where(VirtualDisk.pool_id == query.pool_id)

        if query.search:
            statement = statement.where(
                contains_text(query.search, VirtualDisk.volume_name, VirtualDisk.id, VirtualDisk.origin_vm_id)
            )

        if query.after is not None:
            statement = statement.where(VirtualDisk.id > query.after)

        if owner_filter is not None:
            statement = statement.where(owner_filter)

        rows = [(disk, vm) for disk, vm in (await self._session.execute(statement)).all()]
        return await hydrate_disk_records(self._session, rows)

    async def lock_disks(self, project_id: UUID, disk_ids: list[UUID]) -> list[VirtualDisk]:
        """
        Lock requested disks in deterministic id order until the transaction completes.

        :param project_id: the project.
        :param disk_ids: disk identities to lock.
        """
        if not disk_ids:
            return []

        statement = (
            select(VirtualDisk)
            .where(VirtualDisk.project_id == project_id, VirtualDisk.id.in_(sorted(set(disk_ids))))
            .order_by(VirtualDisk.id)
            .with_for_update()
        )
        return list((await self._session.scalars(statement)).all())

    async def lock_source_vms(self, project_id: UUID, vm_ids: list[UUID]) -> list[ManagedVm]:
        """
        Lock source VMs in ascending id order so attach and cleanup serialize cleanly.

        :param project_id: the project.
        :param vm_ids: source VM ids.
        """
        if not vm_ids:
            return []

        statement = (
            select(ManagedVm)
            .where(ManagedVm.project_id == project_id, ManagedVm.id.in_(sorted(set(vm_ids))))
            .order_by(ManagedVm.id)
            .with_for_update()
        )
        return list((await self._session.scalars(statement)).all())

    async def active_cleanup_exists(self, vm_id: UUID) -> bool:
        """
        Tell whether the VM already has a pending, running or completed cleanup task.

        :param vm_id: the deleted VM.
        """
        statement = select(OperationTask.id).where(
            OperationTask.vm_id == vm_id,
            OperationTask.kind == "CLEANUP",
            OperationTask.status.in_(BLOCKING_CLEANUP_STATUSES),
        )
        return await self._session.scalar(statement) is not None

    async def is_fenced(self, source_vm_id: UUID) -> bool:
        """
        Tell whether source-VM cleanup is permanently fenced due to disk reuse.

        :param source_vm_id: the deleted source VM.
        """
        return (
            await self._session.scalar(
                select(RetainedDiskFence.source_vm_id).where(RetainedDiskFence.source_vm_id == source_vm_id)
            )
            is not None
        )

    def add_fences(self, fences: list[RetainedDiskFence]) -> None:
        """
        Record permanent source-VM cleanup fences in the transaction.

        :param fences: new fence rows.
        """
        self._session.add_all(fences)

    async def existing_fences(self, source_vm_ids: list[UUID]) -> set[UUID]:
        """
        Return which source VM ids already have a cleanup fence.

        :param source_vm_ids: source VM ids to check.
        :return: Which source VM ids already have a cleanup fence.
        """
        return await existing_fences(self._session, source_vm_ids)

    async def active_attachments_for_disks(self, disk_ids: list[UUID]) -> list[DiskAttachment]:
        """
        Return any active attachment records holding any of ``disk_ids``.

        :param disk_ids: disk identities.
        :return: Any active attachment records holding any of ``disk_ids``.
        """
        return await active_attachments_for_disks(self._session, disk_ids)

    async def active_attachments_for_vm(self, vm_id: UUID) -> list[tuple[DiskAttachment, VirtualDisk]]:
        """
        Return a VM's active attached retained disks ordered by attachment slot.

        :param vm_id: the VM holding the attachments.
        :return: A VM's active attached retained disks ordered by attachment slot.
        """
        statement = (
            select(DiskAttachment, VirtualDisk)
            .join(VirtualDisk, VirtualDisk.id == DiskAttachment.disk_id)
            .where(
                DiskAttachment.vm_id == vm_id,
                DiskAttachment.state.in_(ACTIVE_ATTACHMENT_STATES),
            )
            .order_by(DiskAttachment.slot)
        )
        return [(att, disk) for att, disk in (await self._session.execute(statement)).all()]

    def add_attachments(self, attachments: list[DiskAttachment]) -> None:
        """
        Add retained disk attachment records to the transaction.

        :param attachments: new attachment rows.
        """
        self._session.add_all(attachments)

    async def settle_vm_attachments(self, vm_id: UUID, transition: AttachmentTransition) -> None:
        """
        Transition disk attachments belonging to a VM.

        :param vm_id: VM holding the attachments.
        :param transition: target state and match criteria.
        """
        statement = update(DiskAttachment).where(
            DiskAttachment.vm_id == vm_id,
            DiskAttachment.state.in_(transition.only_states),
        )
        if transition.only_disk_ids is not None:
            statement = statement.where(DiskAttachment.disk_id.in_(transition.only_disk_ids))

        if transition.exclude_disk_ids is not None:
            statement = statement.where(~DiskAttachment.disk_id.in_(transition.exclude_disk_ids))

        await self._session.execute(statement.values(state=transition.to_state))

    def add_retention_receipts(self, receipts: list[RetentionReceipt]) -> None:
        """
        Record immutable retention receipts when retained disks survive VM deletion.

        :param receipts: receipt rows.
        """
        self._session.add_all(receipts)
