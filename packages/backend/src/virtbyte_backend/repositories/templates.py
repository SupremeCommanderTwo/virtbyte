"""
Reading and writing VM templates and their idempotency records.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import TemplateRequest, VmTemplate
from virtbyte_backend.repositories.filters import contains_text

__all__ = ["TemplateRepository"]


class TemplateRepository:
    """
    Queries and writes of the ``vm_templates`` and ``template_requests`` tables.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's database session.
        """
        self._session = session

    async def page(self, project_id: UUID, *, search: str | None, after: UUID | None, limit: int) -> list[VmTemplate]:
        """
        Return a page of a project's templates, ordered by id.

        :param project_id: the project.
        :param search: literal, case-insensitive text matched in the name, the template id and the image id.
        :param after: the last id of the previous page.
        :param limit: the page size.
        :return: A page of a project's templates, ordered by id.
        """
        statement = select(VmTemplate).where(VmTemplate.project_id == project_id).order_by(VmTemplate.id).limit(limit)

        if search:
            statement = statement.where(
                contains_text(search, VmTemplate.name, VmTemplate.id, VmTemplate.image_version_id)
            )

        if after is not None:
            statement = statement.where(VmTemplate.id > after)

        return list((await self._session.scalars(statement)).all())

    async def get(self, project_id: UUID, template_id: UUID) -> VmTemplate | None:
        """
        Return one template of a project, or ``None``.

        :param project_id: the project.
        :param template_id: the template.
        :return: One template of a project, or ``None``.
        """
        statement = select(VmTemplate).where(VmTemplate.project_id == project_id, VmTemplate.id == template_id)
        return await self._session.scalar(statement)

    async def count(self, project_id: UUID) -> int:
        """
        Count a project's templates.

        :param project_id: the project.
        """
        statement = select(func.count()).select_from(VmTemplate).where(VmTemplate.project_id == project_id)
        return int(await self._session.scalar(statement) or 0)

    async def request(self, project_id: UUID, actor: str, key: str) -> TemplateRequest | None:
        """
        Return the record of an earlier request with this idempotency key, or ``None``.

        :param project_id: the project.
        :param actor: who sent it; keys are scoped to their sender.
        :param key: the ``Idempotency-Key``.
        :return: The record of an earlier request with this idempotency key, or ``None``.
        """
        return await self._session.get(TemplateRequest, (project_id, actor, key))

    async def add(self, template: VmTemplate) -> None:
        """
        Insert a template and assign its id.

        :param template: the new template.
        :raises DuplicateError: if a constraint refuses it.
        """
        await self._insert(template)

    async def add_request(self, request: TemplateRequest) -> None:
        """
        Remember which template an idempotency key created.

        :param request: the record.
        :raises DuplicateError: if the key was taken concurrently.
        """
        await self._insert(request)

    async def _insert(self, row: VmTemplate | TemplateRequest) -> None:
        """
        Insert a row now, so a constraint violation surfaces inside the use case.

        :param row: the new row.
        :raises DuplicateError: if a constraint refuses it.
        """
        try:
            self._session.add(row)
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(type(row).__name__) from error
