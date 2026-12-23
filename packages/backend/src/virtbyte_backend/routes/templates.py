"""
The templates HTTP API.
"""

from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status

from virtbyte_backend.dependencies import (
    get_template_service,
    require_csrf,
    require_project_capability,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.schemas.templates import TemplateCreate, TemplatePage, TemplateView
from virtbyte_backend.services.templates import TemplateService

__all__ = ["router"]

MAX_SEARCH_LENGTH: Final[int] = 128

router = APIRouter(prefix="/api/v1/projects/{project_id}/templates", tags=["templates"])


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_template(
    project_id: UUID,
    body: TemplateCreate,
    principal: Annotated[Principal, Depends(require_project_capability("template.manage"))],
    templates: Annotated[TemplateService, Depends(get_template_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)] = None,
) -> TemplateView:
    """
    Create an immutable template over a READY image; requires ``template.manage``.

    :param project_id: the project.
    :param body: the template's defaults.
    :param principal: authenticated caller holding ``template.manage``.
    :param templates: the template service.
    :param idempotency_key: makes a retry return the original template.
    :raises HTTPException: 403, 404, 409 or 422.
    """
    template, _ = await templates.create(project_id, body, actor=principal.actor, key=idempotency_key)
    return template


@router.get("", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def list_templates(
    page: Annotated[ForwardPageParams, Depends()],
    project_id: UUID,
    templates: Annotated[TemplateService, Depends(get_template_service)],
    search: Annotated[str | None, Query(max_length=MAX_SEARCH_LENGTH)] = None,
) -> TemplatePage:
    """
    List the project's templates.

    :param page: cursor and requested page size.
    :param project_id: the project.
    :param templates: the template service.
    :param search: literal text matched in names and ids.
    :return: The project's templates.
    """
    return await templates.list_templates(project_id, search=search, page=page)


@router.get("/{template_id}", dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def get_template(
    project_id: UUID,
    template_id: UUID,
    templates: Annotated[TemplateService, Depends(get_template_service)],
) -> TemplateView:
    """
    Return one template.

    :param project_id: the project.
    :param template_id: the template.
    :param templates: the template service.
    :raises HTTPException: 404 if it is not in the project.
    :return: One template.
    """
    return await templates.get_template(project_id, template_id)
