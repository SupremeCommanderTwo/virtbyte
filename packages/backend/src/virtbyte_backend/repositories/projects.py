"""
Storing and reading projects.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import Project, ProjectMembership

__all__ = ["ProjectRepository"]


class ProjectRepository:
    """
    Queries and writes of the ``projects`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def get(self, project_id: UUID) -> Project | None:
        """
        Return a project, or ``None``.

        :param project_id: the project.
        :return: A project, or ``None``.
        """
        return await self._session.get(Project, project_id)

    async def lock(self, project_id: UUID) -> Project | None:
        """
        Return a project and hold its row lock until the transaction ends.

        :param project_id: the project.
        :return: A project and hold its row lock until the transaction ends.
        """
        return await self._session.scalar(select(Project).where(Project.id == project_id).with_for_update())

    async def page(self, *, member: UUID | None, after: UUID | None, limit: int) -> list[Project]:
        """
        Return a page of projects ordered by id.

        Membership filters before the limit, so a page is never short because of
        projects the caller cannot see.

        :param member: only projects this user belongs to; ``None`` for all.
        :param after: the last id of the previous page, or ``None``.
        :param limit: the page size.
        :return: A page of projects ordered by id.
        """
        statement = select(Project).order_by(Project.id).limit(limit)
        if member is not None:
            statement = statement.join(ProjectMembership, ProjectMembership.project_id == Project.id).where(
                ProjectMembership.user_id == member
            )

        if after is not None:
            statement = statement.where(Project.id > after)

        return list((await self._session.scalars(statement)).all())

    async def add(self, project: Project) -> None:
        """
        Insert a project and assign its id.

        :param project: the new project.
        :raises DuplicateError: if the name is taken, ignoring case.
        """
        try:
            self._session.add(project)
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(project.name) from error
