"""
Reading, locking and claiming image versions.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.list_queries import ImageQuery
from virtbyte_backend.models import ImageVersion, ManagedVm, VmTemplate
from virtbyte_backend.repositories.filters import contains_text

__all__ = ["ImageRepository"]


class ImageRepository:
    """
    Queries and writes of the ``image_versions`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's or worker's database session.
        """
        self._session = session

    async def page(self, project_id: UUID, query: ImageQuery) -> list[ImageVersion]:
        """
        Return a page of a project's versions, ordered by id; filters apply before the page is cut.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's versions, ordered by id; filters apply before the page is cut.
        """
        statement = (
            select(ImageVersion)
            .where(ImageVersion.project_id == project_id)
            .order_by(ImageVersion.id)
            .limit(query.limit)
        )

        if query.search:
            statement = statement.where(contains_text(query.search, ImageVersion.name, ImageVersion.id))

        if query.ready_only:
            statement = statement.where(ImageVersion.state == ImageState.READY)

        if query.after is not None:
            statement = statement.where(ImageVersion.id > query.after)

        return list((await self._session.scalars(statement)).all())

    async def get(self, project_id: UUID, image_id: UUID) -> ImageVersion | None:
        """
        Return one version of a project, or ``None``.

        :param project_id: the project.
        :param image_id: the version.
        :return: One version of a project, or ``None``.
        """
        statement = select(ImageVersion).where(ImageVersion.project_id == project_id, ImageVersion.id == image_id)
        return await self._session.scalar(statement)

    async def lock(self, project_id: UUID, image_id: UUID) -> ImageVersion | None:
        """
        Return one version of a project and hold its row lock until the transaction ends.

        :param project_id: the project.
        :param image_id: the version.
        :return: One version of a project and hold its row lock until the transaction ends.
        """
        statement = select(ImageVersion).where(ImageVersion.project_id == project_id, ImageVersion.id == image_id)
        return await self._session.scalar(statement.with_for_update().execution_options(populate_existing=True))

    async def by_id(self, image_id: UUID) -> ImageVersion | None:
        """
        Return a version, whatever its project, or ``None``.

        :param image_id: the version.
        :return: A version, whatever its project, or ``None``.
        """
        return await self._session.get(ImageVersion, image_id)

    async def lock_by_id(self, image_id: UUID) -> ImageVersion | None:
        """
        Return a version, whatever its project, holding its row lock.

        :param image_id: the version.
        :return: A version, whatever its project, holding its row lock.
        """
        statement = select(ImageVersion).where(ImageVersion.id == image_id)
        return await self._session.scalar(statement.with_for_update().execution_options(populate_existing=True))

    async def reservations(self, project_id: UUID) -> tuple[int, int]:
        """
        Count a project's live versions and the source bytes they reserve.

        :param project_id: the project.
        :return: the number of versions and their reserved bytes.
        """
        statement = select(func.count(), func.coalesce(func.sum(ImageVersion.source_bytes), 0)).where(
            ImageVersion.project_id == project_id, ImageVersion.state != ImageState.FAILED
        )
        count, reserved = (await self._session.execute(statement)).one()
        return int(count), int(reserved)

    async def add(self, image: ImageVersion) -> None:
        """
        Insert a version and assign its id.

        :param image: the new version.
        """
        self._session.add(image)
        await self._session.flush()

    async def expired_uploads(self, now: datetime) -> list[ImageVersion]:
        """
        Lock the uploads whose lease ran out; rows another worker holds are skipped.

        :param now: the current time.
        """
        statement = select(ImageVersion).where(
            ImageVersion.state == ImageState.UPLOADING, ImageVersion.lease_until < now
        )
        return list((await self._session.scalars(statement.with_for_update(skip_locked=True))).all())

    async def next_to_validate(self, now: datetime) -> ImageVersion | None:
        """
        Lock the oldest version waiting for validation, or whose validation lease ran out.

        :param now: the current time.
        """
        waiting = or_(
            ImageVersion.state == ImageState.PENDING,
            (ImageVersion.state == ImageState.VALIDATING) & (ImageVersion.lease_until < now),
        )
        statement = select(ImageVersion).where(waiting).order_by(ImageVersion.created_at).limit(1)
        return await self._session.scalar(statement.with_for_update(skip_locked=True))

    async def is_referenced(self, image_id: UUID) -> bool:
        """
        Return whether any non-deleted VM or VM template still references ``image_id``.

        :param image_id: image version UUID.
        :return: Whether any non-deleted VM or VM template still references ``image_id``.
        """
        vm_stmt = select(ManagedVm.id).where(ManagedVm.image_version_id == image_id, ManagedVm.deleted_at.is_(None))
        if await self._session.scalar(vm_stmt.limit(1)) is not None:
            return True

        tpl_stmt = select(VmTemplate.id).where(VmTemplate.image_version_id == image_id)
        return await self._session.scalar(tpl_stmt.limit(1)) is not None

    async def delete(self, image: ImageVersion) -> None:
        """
        Delete an ``ImageVersion`` row from the session.

        :param image: image version entity.
        """
        await self._session.delete(image)
