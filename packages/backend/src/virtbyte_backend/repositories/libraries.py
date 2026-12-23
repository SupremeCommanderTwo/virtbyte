"""
Persistence queries for Content Libraries, library catalog items, and OS Customization Specifications.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import ContentLibrary, ContentLibraryItem, CustomizationSpec

__all__ = ["LibraryRepository"]


class LibraryRepository:
    """
    Queries and mutations for ``content_libraries``, ``content_library_items``, and ``customization_specs``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request database session.
        """
        self._session = session

    async def list_libraries(self, project_id: UUID) -> list[ContentLibrary]:
        """
        List all content libraries owned by ``project_id``.

        :param project_id: owning project UUID.
        :return: All content libraries owned by ``project_id``.
        """
        stmt = select(ContentLibrary).where(ContentLibrary.project_id == project_id).order_by(ContentLibrary.name)
        return list((await self._session.scalars(stmt)).all())

    async def item_counts(self, project_id: UUID) -> dict[UUID, int]:
        """
        Return ``library_id -> item count`` for every library in ``project_id``.

        :param project_id: owning project UUID.
        :return: ``library_id -> item count`` for every library in ``project_id``.
        """
        stmt = (
            select(ContentLibraryItem.library_id, func.count())
            .where(ContentLibraryItem.project_id == project_id)
            .group_by(ContentLibraryItem.library_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {lib_id: int(total) for lib_id, total in rows}

    async def get_library(self, project_id: UUID, library_id: UUID) -> ContentLibrary | None:
        """
        Return one content library scoped to ``project_id``, or ``None``.

        :param project_id: owning project UUID.
        :param library_id: content library UUID.
        :return: One content library scoped to ``project_id``, or ``None``.
        """
        stmt = select(ContentLibrary).where(ContentLibrary.project_id == project_id, ContentLibrary.id == library_id)
        return await self._session.scalar(stmt)

    async def lock_library(self, project_id: UUID, library_id: UUID) -> ContentLibrary | None:
        """
        Lock and return one content library row within ``project_id``.

        :param project_id: owning project UUID.
        :param library_id: content library UUID.
        """
        stmt = (
            select(ContentLibrary)
            .where(ContentLibrary.project_id == project_id, ContentLibrary.id == library_id)
            .with_for_update()
        )
        return await self._session.scalar(stmt)

    async def add_library(self, library: ContentLibrary) -> None:
        """
        Persist a new content library row.

        :param library: ORM row to insert.
        :raises DuplicateError: when the project already has a library with that name.
        """
        self._session.add(library)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError from error

    async def delete_library(self, library: ContentLibrary) -> None:
        """
        Delete a content library and its catalog items.

        :param library: ORM row to delete.
        """
        await self._session.delete(library)
        await self._session.flush()

    async def list_items(self, project_id: UUID, library_id: UUID) -> list[ContentLibraryItem]:
        """
        List catalog items belonging to ``library_id`` within ``project_id``.

        :param project_id: owning project UUID.
        :param library_id: content library UUID.
        :return: The list of catalog items belonging to ``library_id`` within ``project_id``.
        """
        stmt = (
            select(ContentLibraryItem)
            .where(ContentLibraryItem.project_id == project_id, ContentLibraryItem.library_id == library_id)
            .order_by(ContentLibraryItem.name, ContentLibraryItem.version)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_item(self, project_id: UUID, library_id: UUID, item_id: UUID) -> ContentLibraryItem | None:
        """
        Return one catalog item within ``library_id``, or ``None``.

        :param project_id: owning project UUID.
        :param library_id: content library UUID.
        :param item_id: catalog item UUID.
        :return: One catalog item within ``library_id``, or ``None``.
        """
        stmt = select(ContentLibraryItem).where(
            ContentLibraryItem.project_id == project_id,
            ContentLibraryItem.library_id == library_id,
            ContentLibraryItem.id == item_id,
        )
        return await self._session.scalar(stmt)

    async def find_item_by_version(self, library_id: UUID, name: str, version: str) -> ContentLibraryItem | None:
        """
        Find an existing catalog item by ``(library_id, name, version)``.

        :param library_id: content library UUID.
        :param name: item name.
        :param version: item version tag.
        :return: An existing catalog item by ``(library_id, name, version)``.
        """
        stmt = select(ContentLibraryItem).where(
            ContentLibraryItem.library_id == library_id,
            ContentLibraryItem.name == name,
            ContentLibraryItem.version == version,
        )
        return await self._session.scalar(stmt)

    async def add_item(self, item: ContentLibraryItem) -> None:
        """
        Persist a catalog item row.

        :param item: ORM row to insert.
        :raises DuplicateError: when the version already exists in the library.
        """
        self._session.add(item)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError from error

    async def delete_item(self, item: ContentLibraryItem) -> None:
        """
        Remove a catalog item from its content library.

        :param item: ORM row to remove.
        """
        await self._session.delete(item)
        await self._session.flush()

    async def list_specs(self, project_id: UUID) -> list[CustomizationSpec]:
        """
        List all OS customization specifications in ``project_id``.

        :param project_id: owning project UUID.
        :return: All OS customization specifications in ``project_id``.
        """
        stmt = (
            select(CustomizationSpec).where(CustomizationSpec.project_id == project_id).order_by(CustomizationSpec.name)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_spec(self, project_id: UUID, spec_id: UUID) -> CustomizationSpec | None:
        """
        Return one OS customization specification in ``project_id``, or ``None``.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :return: One OS customization specification in ``project_id``, or ``None``.
        """
        stmt = select(CustomizationSpec).where(
            CustomizationSpec.project_id == project_id, CustomizationSpec.id == spec_id
        )
        return await self._session.scalar(stmt)

    async def add_spec(self, spec: CustomizationSpec) -> None:
        """
        Persist a new OS customization specification row.

        :param spec: ORM row to insert.
        :raises DuplicateError: when the spec name is already taken in the project.
        """
        self._session.add(spec)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError from error

    async def delete_spec(self, spec: CustomizationSpec) -> None:
        """
        Delete an OS customization specification.

        :param spec: ORM row to delete.
        """
        await self._session.delete(spec)
        await self._session.flush()
