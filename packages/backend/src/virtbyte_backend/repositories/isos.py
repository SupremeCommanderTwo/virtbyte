"""
Database access to project ISO images and their active VM references.
"""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import ACTIVE_STATUSES
from virtbyte_backend.models import IsoImage, ManagedVm, OperationTask

__all__ = ["IsoRepository"]


class IsoRepository:
    """
    Queries and writes for the project ISO library.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request-scoped SQLAlchemy async session.
        """
        self._session = session

    async def list_isos(self, project_id: UUID) -> list[IsoImage]:
        """
        List ISO images belonging to ``project_id``.

        :param project_id: project UUID.
        :return: The list of iSO images belonging to ``project_id``.
        """
        stmt = (
            select(IsoImage).where(IsoImage.project_id == project_id).order_by(IsoImage.created_at.desc(), IsoImage.id)
        )
        return list(await self._session.scalars(stmt))

    async def get_iso(self, project_id: UUID, iso_id: UUID, *, lock: bool = False) -> IsoImage | None:
        """
        Fetch one project-owned ISO image.

        :param project_id: project UUID.
        :param iso_id: ISO image UUID.
        :param lock: serialize a mount or deletion with other changes to this ISO.
        :return: One project-owned ISO image.
        """
        stmt = select(IsoImage).where(IsoImage.id == iso_id, IsoImage.project_id == project_id)
        if lock:
            stmt = stmt.with_for_update()

        return await self._session.scalar(stmt)

    async def iso_in_use(self, project_id: UUID, iso_id: UUID) -> bool:
        """
        Check confirmed mounts and unfinished commands that can insert the ISO.

        :param project_id: owning project UUID.
        :param iso_id: ISO UUID, locked by the caller.
        """
        mounted = (
            select(ManagedVm.id)
            .where(
                ManagedVm.project_id == project_id,
                ManagedVm.iso_image_id == iso_id,
                ManagedVm.deleted_at.is_(None),
            )
            .limit(1)
        )
        if await self._session.scalar(mounted) is not None:
            return True

        pending = (
            select(OperationTask.id)
            .where(
                OperationTask.project_id == project_id,
                OperationTask.status.in_(ACTIVE_STATUSES),
                or_(
                    OperationTask.command["configure"]["iso"]["iso_id"].astext == str(iso_id),
                    OperationTask.command["provision"]["iso"]["iso_id"].astext == str(iso_id),
                ),
            )
            .limit(1)
        )
        return await self._session.scalar(pending) is not None

    async def get_iso_by_id(self, iso_id: UUID) -> IsoImage | None:
        """
        Fetch an ISO image by primary key.

        :param iso_id: ISO image UUID.
        :return: An ISO image by primary key.
        """
        return await self._session.get(IsoImage, iso_id)

    async def add_iso(self, iso: IsoImage) -> None:
        """
        Persist a newly reserved ISO library row.

        :param iso: ORM row.
        """
        self._session.add(iso)
        await self._session.flush()

    async def delete_iso(self, iso: IsoImage) -> None:
        """
        Delete an ISO library row.

        :param iso: ORM row.
        """
        await self._session.delete(iso)

    async def commit(self) -> None:
        """
        Commit the current session transaction, e.g. to persist failure state before raising.
        """
        await self._session.commit()
