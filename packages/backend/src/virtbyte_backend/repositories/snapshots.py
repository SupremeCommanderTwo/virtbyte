"""
Snapshot records of managed VMs.
"""

from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import VmSnapshot

__all__ = ["SnapshotRepository"]


class SnapshotRepository:
    """
    Queries and writes of the ``vm_snapshots`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's or worker's database session.
        """
        self._session = session

    async def of_vm(self, project_id: UUID, vm_id: UUID) -> list[VmSnapshot]:
        """
        Return a VM's snapshots, oldest first.

        :param project_id: the project the VM must belong to.
        :param vm_id: the VM.
        :return: A VM's snapshots, oldest first.
        """
        statement = (
            select(VmSnapshot)
            .where(VmSnapshot.project_id == project_id, VmSnapshot.vm_id == vm_id)
            .order_by(VmSnapshot.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def count(self, vm_id: UUID) -> int:
        """
        Count a VM's snapshots.

        :param vm_id: the VM.
        """
        statement = select(func.count()).select_from(VmSnapshot).where(VmSnapshot.vm_id == vm_id)
        return int(await self._session.scalar(statement) or 0)

    async def name_taken(self, vm_id: UUID, name: str) -> bool:
        """
        Tell whether a VM has a snapshot with this name, ignoring case.

        :param vm_id: the VM.
        :param name: the name.
        """
        statement = select(VmSnapshot.id).where(VmSnapshot.vm_id == vm_id, func.lower(VmSnapshot.name) == name.lower())
        return await self._session.scalar(statement) is not None

    async def get(self, snapshot_id: UUID) -> VmSnapshot | None:
        """
        Return a snapshot, or ``None``.

        :param snapshot_id: the snapshot.
        :return: A snapshot, or ``None``.
        """
        return await self._session.get(VmSnapshot, snapshot_id)

    async def lock(self, vm_id: UUID, snapshot_id: UUID) -> VmSnapshot | None:
        """
        Return one of a VM's snapshots, holding its row lock.

        :param vm_id: the VM.
        :param snapshot_id: the snapshot.
        :return: One of a VM's snapshots, holding its row lock.
        """
        statement = select(VmSnapshot).where(VmSnapshot.id == snapshot_id, VmSnapshot.vm_id == vm_id)
        return await self._session.scalar(statement.with_for_update())

    async def add(self, snapshot: VmSnapshot) -> None:
        """
        Insert a snapshot and assign its id.

        :param snapshot: the new snapshot.
        """
        self._session.add(snapshot)
        await self._session.flush()

    async def delete(self, snapshot: VmSnapshot) -> None:
        """
        Delete one snapshot record.

        :param snapshot: the snapshot.
        """
        await self._session.delete(snapshot)

    async def current_of_vm(self, vm_id: UUID) -> VmSnapshot | None:
        """
        Return the snapshot currently marked active (``is_current=True``) for ``vm_id``.

        :param vm_id: target VM UUID.
        :return: The snapshot currently marked active (``is_current=True``) for ``vm_id``.
        """
        statement = select(VmSnapshot).where(VmSnapshot.vm_id == vm_id, VmSnapshot.is_current.is_(True)).limit(1)
        return await self._session.scalar(statement)

    async def set_current(self, vm_id: UUID, current_snapshot_id: UUID | None) -> None:
        """
        Mark ``current_snapshot_id`` as the sole active head pointer for ``vm_id``.

        :param vm_id: target VM UUID.
        :param current_snapshot_id: active snapshot UUID, or ``None``.
        """
        await self._session.execute(update(VmSnapshot).where(VmSnapshot.vm_id == vm_id).values(is_current=False))
        if current_snapshot_id is not None:
            await self._session.execute(
                update(VmSnapshot)
                .where(VmSnapshot.id == current_snapshot_id, VmSnapshot.vm_id == vm_id)
                .values(is_current=True)
            )

    async def reparent_children(self, vm_id: UUID, deleted_id: UUID, new_parent_id: UUID | None) -> None:
        """
        Re-parent direct child snapshots onto ``new_parent_id`` when deleting ``deleted_id``.

        :param vm_id: owning VM UUID.
        :param deleted_id: deleted snapshot UUID.
        :param new_parent_id: replacement parent UUID or ``None``.
        """
        await self._session.execute(
            update(VmSnapshot)
            .where(VmSnapshot.vm_id == vm_id, VmSnapshot.parent_id == deleted_id)
            .values(parent_id=new_parent_id)
        )
