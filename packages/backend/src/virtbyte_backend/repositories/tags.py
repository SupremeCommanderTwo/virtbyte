"""
Repository queries and mutations for vSphere-style tag categories, tags, and assignments.
"""

from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.bulk_vm import effective_power
from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import DiscoveredVm, ManagedVm, Tag, TagAssignment, TagCategory, Vapp

__all__ = ["TagRepository"]


class TagRepository:
    """
    Persistence layer for ``tag_categories``, ``tags``, and ``tag_assignments``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the request-scoped SQLAlchemy async session.

        :param session: active database session.
        """
        self._session = session

    async def list_categories(self, project_id: UUID) -> list[TagCategory]:
        """
        Return global and project-scoped tag categories ordered alphabetically.

        :param project_id: project UUID.
        :return: Global and project-scoped tag categories ordered alphabetically.
        """
        statement = (
            select(TagCategory)
            .where(or_(TagCategory.project_id == project_id, TagCategory.project_id.is_(None)))
            .order_by(TagCategory.project_id.is_(None).desc(), func.lower(TagCategory.name))
        )
        return list((await self._session.scalars(statement)).all())

    async def get_category(self, category_id: UUID) -> TagCategory | None:
        """
        Return a single tag category by ID.

        :param category_id: category UUID.
        :return: A single tag category by ID.
        """
        return await self._session.get(TagCategory, category_id)

    async def add_category(self, category: TagCategory) -> None:
        """
        Persist a new ``TagCategory``, raising ``DuplicateError`` on name collision.

        :param category: new ORM instance.
        """
        self._session.add(category)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(category.name) from error

    async def delete_category(self, category: TagCategory) -> None:
        """
        Remove a tag category and cascade-delete its tags and assignments.

        :param category: ORM instance.
        """
        await self._session.delete(category)
        await self._session.flush()

    async def list_tags_for_categories(self, category_ids: list[UUID]) -> list[Tag]:
        """
        Return tags belonging to any of ``category_ids`` ordered by name.

        :param category_ids: category UUIDs.
        :return: Tags belonging to any of ``category_ids`` ordered by name.
        """
        if not category_ids:
            return []

        statement = select(Tag).where(Tag.category_id.in_(category_ids)).order_by(func.lower(Tag.name))
        return list((await self._session.scalars(statement)).all())

    async def get_tag(self, tag_id: UUID) -> Tag | None:
        """
        Return one ``Tag`` by ID.

        :param tag_id: tag UUID.
        :return: One ``Tag`` by ID.
        """
        return await self._session.get(Tag, tag_id)

    async def add_tag(self, tag: Tag) -> None:
        """
        Persist a new ``Tag``, raising ``DuplicateError`` on duplicate name within category.

        :param tag: new ORM instance.
        """
        self._session.add(tag)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(tag.name) from error

    async def delete_tag(self, tag: Tag) -> None:
        """
        Remove a ``Tag`` and its assignments.

        :param tag: ORM instance.
        """
        await self._session.delete(tag)
        await self._session.flush()

    async def assignment_counts(self, tag_ids: list[UUID], project_id: UUID) -> dict[UUID, int]:
        """
        Return count of assignments visible in ``project_id`` keyed by ``tag_id``.

        :param tag_ids: tag UUIDs to summarize.
        :param project_id: project UUID filter.
        :return: Count of assignments visible in ``project_id`` keyed by ``tag_id``.
        """
        if not tag_ids:
            return {}

        statement = (
            select(TagAssignment.tag_id, func.count(TagAssignment.id))
            .where(
                TagAssignment.tag_id.in_(tag_ids),
                or_(TagAssignment.project_id == project_id, TagAssignment.project_id.is_(None)),
            )
            .group_by(TagAssignment.tag_id)
        )
        return {row[0]: int(row[1]) for row in (await self._session.execute(statement)).all()}

    async def list_assignments(
        self,
        project_id: UUID,
        *,
        resource_kind: str | None = None,
        resource_id: UUID | None = None,
        tag_id: UUID | None = None,
    ) -> list[tuple[TagAssignment, Tag, TagCategory]]:
        """
        List tag assignments visible in ``project_id`` joined with tag and category metadata.

        :param project_id: project UUID.
        :param resource_kind: optional resource kind filter.
        :param resource_id: optional resource UUID filter.
        :param tag_id: optional tag UUID filter.
        :return: The list of tag assignments visible in ``project_id`` joined with tag and category metadata.
        """
        statement = (
            select(TagAssignment, Tag, TagCategory)
            .join(Tag, Tag.id == TagAssignment.tag_id)
            .join(TagCategory, TagCategory.id == Tag.category_id)
            .where(or_(TagAssignment.project_id == project_id, TagAssignment.project_id.is_(None)))
        )
        if resource_kind is not None:
            statement = statement.where(TagAssignment.resource_kind == resource_kind)

        if resource_id is not None:
            statement = statement.where(TagAssignment.resource_id == resource_id)

        if tag_id is not None:
            statement = statement.where(TagAssignment.tag_id == tag_id)

        statement = statement.order_by(func.lower(TagCategory.name), func.lower(Tag.name))
        rows = (await self._session.execute(statement)).all()
        return [(a, t, c) for a, t, c in rows]

    async def existing_category_assignments(
        self, category_id: UUID, resource_kind: str, resource_id: UUID
    ) -> list[TagAssignment]:
        """
        Return existing assignments in ``category_id`` for one resource.

        :param category_id: tag category UUID.
        :param resource_kind: target resource kind.
        :param resource_id: target resource UUID.
        :return: Existing assignments in ``category_id`` for one resource.
        """
        statement = select(TagAssignment).where(
            TagAssignment.category_id == category_id,
            TagAssignment.resource_kind == resource_kind,
            TagAssignment.resource_id == resource_id,
        )
        return list((await self._session.scalars(statement)).all())

    async def add_assignment(self, assignment: TagAssignment) -> None:
        """
        Persist a tag assignment row.

        :param assignment: new ORM instance.
        """
        self._session.add(assignment)
        await self._session.flush()

    async def remove_tags_from_resource(self, resource_kind: str, resource_id: UUID, tag_ids: list[UUID]) -> None:
        """
        Remove specified ``tag_ids`` from one target resource.

        :param resource_kind: target object kind.
        :param resource_id: target object UUID.
        :param tag_ids: tag UUIDs to detach.
        """
        if not tag_ids:
            return

        await self._session.execute(
            delete(TagAssignment).where(
                TagAssignment.resource_kind == resource_kind,
                TagAssignment.resource_id == resource_id,
                TagAssignment.tag_id.in_(tag_ids),
            )
        )

    async def get_assignment(self, assignment_id: UUID) -> TagAssignment | None:
        """
        Return a single tag assignment by UUID.

        :param assignment_id: assignment UUID.
        :return: A single tag assignment by UUID.
        """
        return await self._session.get(TagAssignment, assignment_id)

    async def delete_assignment(self, assignment: TagAssignment) -> None:
        """
        Delete a tag assignment row.

        :param assignment: ORM instance.
        """
        await self._session.delete(assignment)
        await self._session.flush()

    async def project_vms_with_tag(self, project_id: UUID, tag_id: UUID) -> list[tuple[ManagedVm, str]]:
        """
        Return non-deleted managed VMs and observed states in ``project_id`` tagged with ``tag_id``.

        :param project_id: owning project UUID.
        :param tag_id: tag UUID.
        :return: Non-deleted managed VMs and observed states in ``project_id`` tagged with ``tag_id``.
        """
        observed = (DiscoveredVm.node_id == ManagedVm.node_id) & (DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid)
        statement = (
            select(ManagedVm, DiscoveredVm.state)
            .outerjoin(DiscoveredVm, observed)
            .join(
                TagAssignment,
                (TagAssignment.resource_kind == "vm") & (TagAssignment.resource_id == ManagedVm.id),
            )
            .where(
                ManagedVm.project_id == project_id,
                ManagedVm.deleted_at.is_(None),
                TagAssignment.tag_id == tag_id,
            )
            .order_by(func.lower(func.coalesce(ManagedVm.display_name, ManagedVm.name)))
        )
        rows = (await self._session.execute(statement)).all()
        return [(vm, effective_power(state, vm.desired_power)) for vm, state in rows]

    async def find_vapp(self, project_id: UUID, vapp_id: UUID) -> Vapp | None:
        """
        Return a project-owned ``Vapp`` by UUID if present.

        :param project_id: project UUID.
        :param vapp_id: vApp UUID.
        :return: A project-owned ``Vapp`` by UUID if present.
        """
        statement = select(Vapp).where(Vapp.id == vapp_id, Vapp.project_id == project_id)
        return await self._session.scalar(statement)
