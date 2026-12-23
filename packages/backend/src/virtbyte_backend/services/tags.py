"""
Application service for vSphere-style tag categories, tags, resource assignments, and bulk VM actions.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourceRef
from virtbyte_backend.domain.tags import (
    TAG_COLORS,
    TagAssignmentInput,
    TagCategoryRules,
    validate_category_types,
    validate_tag_assignment,
)
from virtbyte_backend.errors import DuplicateError, ExtensionConflictError, InvalidRequestError, NotAuthorizedError
from virtbyte_backend.models import Tag, TagAssignment, TagCategory
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.tags import TagRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.vsphere import (
    BulkTagVmActionRequest,
    BulkTagVmActionResult,
    TagAssignmentCreate,
    TagAssignmentView,
    TagCategoryCreate,
    TagCategoryView,
    TagCreate,
    TagView,
)
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.vm_dispatch import (
    BulkVmExecution,
    BulkVmExecutor,
    BulkVmItem,
    BulkVmTarget,
    verify_tag_target_access,
)

__all__ = ["TagService"]


class TagService:
    """
    Coordinates tag category CRUD, validated tag assignment, and bulk operations across tagged VMs.
    """

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        """
        Initialise repositories and clock on the request's database session.

        :param session: active async database session.
        :param clock: UTC clock provider.
        """
        self._clock = clock
        self._tags = TagRepository(session)
        self._audit = AuditRepository(session)

    async def list_categories(self, project_id: UUID) -> list[TagCategoryView]:
        """
        Return all tag categories and child tags visible to ``project_id``.

        :param project_id: project UUID.
        :return: All tag categories and child tags visible to ``project_id``.
        """
        categories = await self._tags.list_categories(project_id)
        tags = await self._tags.list_tags_for_categories([c.id for c in categories])
        counts = await self._tags.assignment_counts([t.id for t in tags], project_id)
        cat_names = {c.id: c.name for c in categories}

        by_cat: dict[UUID, list[TagView]] = {}
        for tag in tags:
            by_cat.setdefault(tag.category_id, []).append(
                TagView(
                    id=tag.id,
                    category_id=tag.category_id,
                    category_name=cat_names.get(tag.category_id),
                    name=tag.name,
                    color=tag.color,
                    description=tag.description,
                    assigned_count=counts.get(tag.id, 0),
                    created_at=tag.created_at,
                )
            )

        return [TagCategoryView.of(c, by_cat.get(c.id, [])) for c in categories]

    async def create_category(
        self, project_id: UUID, body: TagCategoryCreate, *, is_platform_admin: bool, actor: str
    ) -> TagCategoryView:
        """
        Create a project or platform-global tag category.

        :param project_id: active project UUID.
        :param body: category parameters.
        :param is_platform_admin: caller platform admin flag.
        :param actor: audit label.
        """
        if body.global_scope and not is_platform_admin:
            raise NotAuthorizedError("global tag categories require platform admin authority")

        try:
            associable = validate_category_types(body.associable_types)
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error

        scope_project = None if body.global_scope else project_id
        category = TagCategory(
            project_id=scope_project,
            name=body.name.strip(),
            description=body.description.strip(),
            cardinality=body.cardinality,
            associable_types=associable,
        )
        try:
            await self._tags.add_category(category)
        except DuplicateError as error:
            raise ExtensionConflictError(f"tag category '{category.name}' already exists") from error

        self._audit.identity_event(actor=actor, action="tag_category.create", project_id=scope_project)
        return TagCategoryView.of(category, [])

    async def delete_category(
        self, project_id: UUID, category_id: UUID, *, is_platform_admin: bool, actor: str
    ) -> None:
        """
        Delete a tag category and its tags/assignments.

        :param project_id: project UUID.
        :param category_id: category UUID.
        :param is_platform_admin: caller platform admin flag.
        :param actor: audit label.
        """
        category = await self._require_category(project_id, category_id)
        if category.project_id is None and not is_platform_admin:
            raise NotAuthorizedError("only platform admins may delete global tag categories")

        await self._tags.delete_category(category)
        self._audit.identity_event(actor=actor, action="tag_category.delete", project_id=category.project_id)

    async def create_tag(
        self, project_id: UUID, category_id: UUID, body: TagCreate, *, principal: Principal
    ) -> TagView:
        """
        Create one tag inside ``category_id``.

        :param project_id: project UUID.
        :param category_id: parent category UUID.
        :param body: tag definition.
        :param principal: authenticated caller.
        """
        category = await self._require_category(project_id, category_id)
        if category.project_id is None and not principal.platform_admin:
            raise NotAuthorizedError("only platform admins may add tags to global categories")

        if body.color not in TAG_COLORS:
            raise InvalidRequestError(f"unsupported tag color: {body.color}")

        tag = Tag(
            category_id=category.id,
            name=body.name.strip(),
            color=body.color,
            description=body.description.strip(),
        )
        try:
            await self._tags.add_tag(tag)
        except DuplicateError as error:
            raise ExtensionConflictError(f"tag '{tag.name}' already exists in '{category.name}'") from error

        self._audit.identity_event(actor=principal.actor, action="tag.create", project_id=category.project_id)
        return TagView(
            id=tag.id,
            category_id=tag.category_id,
            category_name=category.name,
            name=tag.name,
            color=tag.color,
            description=tag.description,
            assigned_count=0,
            created_at=tag.created_at,
        )

    async def delete_tag(self, project_id: UUID, tag_id: UUID, *, is_platform_admin: bool, actor: str) -> None:
        """
        Delete one tag and detach all of its assignments.

        :param project_id: project UUID.
        :param tag_id: tag UUID.
        :param is_platform_admin: caller platform admin flag.
        :param actor: audit label.
        """
        tag, category = await self._require_tag(project_id, tag_id)
        if category.project_id is None and not is_platform_admin:
            raise NotAuthorizedError("only platform admins may delete tags from global categories")

        await self._tags.delete_tag(tag)
        self._audit.identity_event(actor=actor, action="tag.delete", project_id=category.project_id)

    async def list_assignments(
        self,
        project_id: UUID,
        *,
        resource_kind: str | None = None,
        resource_id: UUID | None = None,
        tag_id: UUID | None = None,
    ) -> list[TagAssignmentView]:
        """
        List tag assignments visible in ``project_id``.

        :param project_id: project UUID.
        :param resource_kind: optional resource kind filter.
        :param resource_id: optional resource UUID filter.
        :param tag_id: optional tag UUID filter.
        :return: The list of tag assignments visible in ``project_id``.
        """
        rows = await self._tags.list_assignments(
            project_id, resource_kind=resource_kind, resource_id=resource_id, tag_id=tag_id
        )
        return [TagAssignmentView.of(assignment, tag, category) for assignment, tag, category in rows]

    async def assign_tag(
        self, project_id: UUID, body: TagAssignmentCreate, *, principal: Principal, projects: ProjectService
    ) -> TagAssignmentView:
        """
        Attach ``body.tag_id`` to a project or platform resource after permission validation.

        :param project_id: active project UUID.
        :param body: assignment request.
        :param principal: authenticated caller.
        :param projects: project RBAC helper.
        """
        tag, category = await self._require_tag(project_id, body.tag_id)
        target_project = await verify_tag_target_access(
            self._tags,
            ResourceRef(project_id, body.resource_kind, body.resource_id),
            principal=principal,
            projects=projects,
        )
        existing = await self._tags.existing_category_assignments(category.id, body.resource_kind, body.resource_id)

        try:
            already_present, to_remove = validate_tag_assignment(
                TagCategoryRules(category.cardinality, category.associable_types or []),
                TagAssignmentInput(body.resource_kind, [item.tag_id for item in existing], tag.id, body.replace_single),
            )
        except ValueError as error:
            raise ExtensionConflictError(str(error)) from error

        if already_present:
            return TagAssignmentView.of(next(i for i in existing if i.tag_id == tag.id), tag, category)

        await self._tags.remove_tags_from_resource(body.resource_kind, body.resource_id, to_remove)
        assignment = TagAssignment(
            tag_id=tag.id,
            category_id=category.id,
            project_id=target_project,
            resource_kind=body.resource_kind,
            resource_id=body.resource_id,
            assigned_by_user_id=principal.user_id,
        )
        await self._tags.add_assignment(assignment)
        self._audit.identity_event(
            actor=principal.actor, action="tag.assign", user_id=principal.user_id, project_id=target_project
        )
        return TagAssignmentView.of(assignment, tag, category)

    async def unassign_tag(self, project_id: UUID, assignment_id: UUID, *, actor: str) -> None:
        """
        Remove a tag assignment visible inside ``project_id``.

        :param project_id: project UUID.
        :param assignment_id: tag assignment UUID.
        :param actor: audit actor label.
        """
        assignment = await self._tags.get_assignment(assignment_id)
        if assignment is None or assignment.project_id not in (project_id, None):
            raise InvalidRequestError("tag assignment not found")

        await self._tags.delete_assignment(assignment)
        self._audit.identity_event(actor=actor, action="tag.unassign", project_id=assignment.project_id)

    async def bulk_vm_action(
        self,
        target: BulkVmTarget,
        body: BulkTagVmActionRequest,
        *,
        executor: BulkVmExecutor,
    ) -> tuple[BulkTagVmActionResult, list[TaskAccepted]]:
        """
        Execute a bulk power or snapshot operation across every project VM assigned ``tag_id``.

        :param target: group identity and authenticated request.
        :param body: bulk operation parameters.
        :param executor: bulk VM admission.

        """
        project_id = target.project_id
        tag_id = target.id

        tag, _ = await self._require_tag(project_id, tag_id)
        vm_rows = await self._tags.project_vms_with_tag(project_id, tag_id)
        items: list[BulkVmItem] = []
        for vm, observed_state in vm_rows:
            items.append(
                BulkVmItem(
                    vm,
                    observed_state=observed_state,
                    operation=body.operation,
                    snapshot_description=f"Bulk tag snapshot ({body.snapshot_name_prefix})",
                    key=f"{target.context.key}:{vm.id}",
                )
            )

        queued, skipped = await executor.execute(
            project_id,
            items,
            BulkVmExecution(
                principal=target.principal,
                audit=target.context,
                now=self._clock(),
                reason=body.reason,
                snapshot_prefix=body.snapshot_name_prefix,
            ),
        )

        res = BulkTagVmActionResult(
            tag_id=tag.id,
            tag_name=tag.name,
            operation=body.operation,
            requested_count=len(vm_rows),
            queued=queued,
            skipped=skipped,
        )
        return res, queued

    async def _require_category(self, project_id: UUID, category_id: UUID) -> TagCategory:
        """
        Return category visible in ``project_id`` or raise ``InvalidRequestError``.

        :param project_id: project UUID.
        :param category_id: category UUID.
        :return: Category visible in ``project_id`` or raise ``InvalidRequestError``.
        """
        category = await self._tags.get_category(category_id)
        if category is None or category.project_id not in (project_id, None):
            raise InvalidRequestError("tag category not found")

        return category

    async def _require_tag(self, project_id: UUID, tag_id: UUID) -> tuple[Tag, TagCategory]:
        """
        Return tag and parent category visible in ``project_id``.

        :param project_id: project UUID.
        :param tag_id: tag UUID.
        :return: Tag and parent category visible in ``project_id``.
        """
        tag = await self._tags.get_tag(tag_id)
        if tag is None:
            raise InvalidRequestError("tag not found")

        return tag, await self._require_category(project_id, tag.category_id)
