"""
Creating and reading immutable VM templates.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.errors import (
    DuplicateError,
    ImageNotReadyError,
    TemplateConflictError,
    TemplateNotFoundError,
    TemplateProjectMissingError,
)
from virtbyte_backend.models import TemplateRequest, VmTemplate
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.templates import TemplateRepository
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.schemas.templates import TemplateCreate, TemplatePage, TemplateView

__all__ = ["TemplateService"]

MAX_TEMPLATES_PER_PROJECT: Final[int] = 128
GIB: Final[int] = 1 << 30


@dataclass(frozen=True, slots=True)
class TemplateIdempotency:
    """
    Acting user, optional idempotency key and request fingerprint.
    """

    actor: str
    key: str | None
    digest: bytes


class TemplateService:
    """
    Templates are written once; a change is a new template.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        """
        self._templates = TemplateRepository(session)
        self._projects = ProjectRepository(session)
        self._images = ImageRepository(session)

    async def create(
        self, project_id: UUID, new: TemplateCreate, *, actor: str, key: str | None
    ) -> tuple[TemplateView, bool]:
        """
        Create a template under the project's lock, or return the one an earlier identical request made.

        :param project_id: the project.
        :param new: the defaults.
        :param actor: who acts; scopes the idempotency key.
        :param key: the optional ``Idempotency-Key``.
        :return: the template and whether it is a replay.
        :raises TemplateProjectMissingError: if the project does not exist.
        :raises TemplateConflictError: if the key was used for other defaults, or the
            project has too many templates.
        :raises ImageNotReadyError: if the image cannot back this template.
        """
        digest = fingerprint(
            name=new.name,
            image=new.image_version_id,
            vcpus=new.vcpus,
            memory=new.memory_mib,
            disk=new.disk_gib,
            hardware=new.hardware,
        )
        if await self._projects.lock(project_id) is None:
            raise TemplateProjectMissingError(str(project_id))

        request = TemplateIdempotency(actor, key, digest)
        earlier = await self._replayed(project_id, request)
        if earlier is not None:
            return earlier, True

        await self._require_image(project_id, new)
        await self._require_room(project_id)
        try:
            template = await self._insert(project_id, new, request)
        except DuplicateError as error:
            raise TemplateConflictError("the template could not be created") from error

        return TemplateView.of(template), False

    async def list_templates(self, project_id: UUID, *, search: str | None, page: ForwardPageParams) -> TemplatePage:
        """
        Return a page of a project's templates, ordered by id.

        :param project_id: the project.
        :param search: literal, case-insensitive text matched in the name, the
            template id and the source image id.
        :param page: cursor and requested page size.
        :return: A page of a project's templates, ordered by id.
        """
        rows = await self._templates.page(project_id, search=search, after=page.after, limit=page.fetch_limit)
        return TemplatePage.from_items([TemplateView.of(template) for template in rows], page.limit)

    async def get_template(self, project_id: UUID, template_id: UUID) -> TemplateView:
        """
        Return one template of a project.

        :param project_id: the project.
        :param template_id: the template.
        :raises TemplateNotFoundError: if it is not in the project.
        :return: One template of a project.
        """
        template = await self._templates.get(project_id, template_id)
        if template is None:
            raise TemplateNotFoundError(str(template_id))

        return TemplateView.of(template)

    async def template_if_named(self, project_id: UUID, template_id: UUID | None) -> TemplateView | None:
        """
        Return the template a request names, or ``None`` if it names none.

        :param project_id: the project.
        :param template_id: the template, if the request has one.
        :raises TemplateNotFoundError: if it is not in the project.
        :return: The template a request names, or ``None`` if it names none.
        """
        if template_id is None:
            return None

        return await self.get_template(project_id, template_id)

    async def _replayed(self, project_id: UUID, request: TemplateIdempotency) -> TemplateView | None:
        """
        Return the template an earlier request with this key created, if there was one.

        :param project_id: the project.
        :param request: actor, optional idempotency key and request fingerprint.
        :raises TemplateConflictError: if the key was used for other defaults.
        :return: The template an earlier request with this key created, if there was one.
        """
        known = (
            await self._templates.request(project_id, request.actor, request.key) if request.key is not None else None
        )
        if known is None:
            return None

        if known.request_hash != request.digest:
            raise TemplateConflictError("the key was used for other defaults")

        return await self.get_template(project_id, known.template_id)

    async def _require_image(self, project_id: UUID, new: TemplateCreate) -> None:
        """
        Require a READY image of the same project whose disk fits the template.

        :param project_id: the project.
        :param new: the requested defaults.
        :raises ImageNotReadyError: if the image does not qualify.
        """
        image = await self._images.get(project_id, new.image_version_id)
        if image is None or image.state != ImageState.READY:
            raise ImageNotReadyError("the image is not a READY version of this project")

        if image.virtual_bytes is None or new.disk_gib * GIB < image.virtual_bytes:
            raise ImageNotReadyError("the disk is smaller than the image")

    async def _require_room(self, project_id: UUID) -> None:
        """
        Refuse a template beyond the project's limit.

        :param project_id: the project, whose lock is held.
        :raises TemplateConflictError: if the project is full.
        """
        if await self._templates.count(project_id) >= MAX_TEMPLATES_PER_PROJECT:
            raise TemplateConflictError("too many templates in the project")

    async def _insert(self, project_id: UUID, new: TemplateCreate, request: TemplateIdempotency) -> VmTemplate:
        """
        Insert the template, and remember the idempotency key if there is one.

        :param project_id: the project.
        :param new: the defaults.
        :param request: actor, optional idempotency key and request fingerprint.
        :raises DuplicateError: if a constraint refuses a row.
        """
        template = VmTemplate(
            project_id=project_id,
            name=new.name,
            image_version_id=new.image_version_id,
            vcpus=new.vcpus,
            memory_mib=new.memory_mib,
            disk_gib=new.disk_gib,
            hardware=new.hardware.model_dump(mode="json"),
        )
        await self._templates.add(template)

        if request.key is not None:
            await self._templates.add_request(
                TemplateRequest(
                    project_id=project_id,
                    actor=request.actor,
                    key=request.key,
                    request_hash=request.digest,
                    template_id=template.id,
                )
            )

        return template
