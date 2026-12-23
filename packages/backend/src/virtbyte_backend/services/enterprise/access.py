"""
Project membership administration, resource ownership transfer, and visible object-ACL filtering helpers.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.enterprise import PERMISSION_CATALOG
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.errors import InvalidRequestError, ProjectForbiddenError, UserNotFoundError
from virtbyte_backend.models import CustomRole, IdentityUser, ProjectMembership
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.enterprise import ObjectPermissionView
from virtbyte_backend.schemas.projects import (
    ProjectMemberUpdate,
    ProjectMemberView,
    ResourceOwnershipTransfer,
    ResourceOwnershipView,
)

__all__ = [
    "ProjectAccessCoordinator",
    "filter_visible_acls",
    "list_members_view",
]

VALID_MEMBER_PERMISSIONS = frozenset(PERMISSION_CATALOG)


async def filter_visible_acls(
    ownership: OwnershipRepository,
    principal: Principal,
    project_id: UUID,
    entries: list[ObjectPermissionView],
) -> list[ObjectPermissionView]:
    """
    Restrict object ACL entries when ``principal`` is scoped to ``own`` resources in ``project_id``.

    :param ownership: ownership repository.
    :param principal: authenticated principal.
    :param project_id: project UUID.
    :param entries: all project ACL entries matching the request filter.
    """
    if not principal.is_scoped_to_own(project_id) or principal.user_id is None:
        return entries

    visible_by_kind: dict[str, set[UUID]] = {}
    filtered: list[ObjectPermissionView] = []
    for entry in entries:
        if entry.subject_user_id == principal.user_id:
            filtered.append(entry)
            continue

        if entry.resource_kind not in visible_by_kind:
            visible_by_kind[entry.resource_kind] = await ownership.visible_acl_resource_ids(
                project_id, principal.user_id, entry.resource_kind
            )

        _, owner_id = await ownership.resource_owner(project_id, entry.resource_kind, entry.resource_id)
        is_owner = owner_id == principal.user_id
        if is_owner or entry.resource_id in visible_by_kind[entry.resource_kind]:
            filtered.append(entry)

    return filtered


async def list_members_view(ownership: OwnershipRepository, project_id: UUID) -> list[ProjectMemberView]:
    """
    Build member roster views for ``project_id``.

    :param ownership: ownership repository.
    :param project_id: project UUID.
    :return: Member roster views for ``project_id``.
    """
    rows = await ownership.list_project_members(project_id)
    roles_by_id = await ownership.role_map()
    return [_member_view(membership, user, roles_by_id) for membership, user in rows]


class ProjectAccessCoordinator:
    """
    Administer project membership and transfer resource ownership in the request transaction.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Initialise the membership and ownership repositories.

        :param session: request database session.
        """
        self._session = session
        self._ownership = OwnershipRepository(session)
        self._users = UserRepository(session)
        self._audit = AuditRepository(session)

    async def update_member(
        self, principal: Principal, project_id: UUID, user_id: UUID, body: ProjectMemberUpdate
    ) -> ProjectMemberView:
        """
        Assign or update a member's custom role, scope and direct permissions.

        :param principal: acting administrator.
        :param project_id: project UUID.
        :param user_id: target user UUID.
        :param body: requested role ID, scope and direct permissions.
        """
        if not await self._ownership.user_exists(user_id):
            raise UserNotFoundError(str(user_id))

        unknown = [p for p in body.permissions if p not in VALID_MEMBER_PERMISSIONS]
        if unknown:
            raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

        if body.role_id is None and not body.permissions:
            raise InvalidRequestError("specify role_id or non-empty permissions")

        missing_role = body.role_id is not None and await self._session.get(CustomRole, body.role_id) is None
        if missing_role:
            raise InvalidRequestError("referenced custom role not found")

        await self._users.set_role(
            user_id, project_id, MembershipAssignment(body.role_id, scope=body.scope, permissions=body.permissions)
        )
        self._audit.identity_event(
            actor=principal.actor,
            action=f"member.set:{body.role_id or 'custom'}:{body.scope}",
            user_id=user_id,
            project_id=project_id,
        )
        for member in await list_members_view(self._ownership, project_id):
            if member.user_id == user_id:
                return member

        raise UserNotFoundError(str(user_id))

    async def transfer_owner(
        self, principal: Principal, project_id: UUID, body: ResourceOwnershipTransfer
    ) -> ResourceOwnershipView:
        """
        Transfer ownership after verifying admin or owner authority.

        :param principal: authenticated actor.
        :param project_id: owning project.
        :param body: target resource and destination owner.
        """
        is_admin = principal.platform_admin or principal.has_project_capability(project_id, "member.manage")
        exists, current_owner = await self._ownership.resource_owner(project_id, body.resource_kind, body.resource_id)
        if not exists:
            raise InvalidRequestError(f"{body.resource_kind} {body.resource_id} not found in project")

        is_owner = principal.user_id is not None and current_owner == principal.user_id
        can_transfer = is_admin or is_owner or principal.has_project_capability(project_id, "ownership.transfer")
        if not can_transfer:
            raise ProjectForbiddenError(str(project_id))

        missing_target = body.owner_user_id is not None and not await self._ownership.user_exists(body.owner_user_id)
        if missing_target:
            raise InvalidRequestError("target owner user not found")

        await self._ownership.transfer_owner(project_id, body.resource_kind, body.resource_id, body.owner_user_id)
        self._audit.identity_event(
            actor=principal.actor,
            action=f"resource.ownership.transfer:{body.resource_kind}",
            user_id=body.owner_user_id,
            project_id=project_id,
        )
        labels = await self._ownership.owner_display_names([body.owner_user_id])
        return ResourceOwnershipView(
            project_id=project_id,
            resource_kind=body.resource_kind,
            resource_id=body.resource_id,
            owner_user_id=body.owner_user_id,
            owner_display_name=labels.get(body.owner_user_id) if body.owner_user_id is not None else None,
        )


def _member_view(membership: ProjectMembership, user: IdentityUser, roles: dict[UUID, CustomRole]) -> ProjectMemberView:
    """
    Resolve a member's direct and inherited permissions for the roster.

    :param membership: project membership.
    :param user: member account.
    :param roles: available custom roles.
    :return: A member's direct and inherited permissions for the roster.
    """
    role = roles.get(membership.role_id) if membership.role_id is not None else None
    direct = set(membership.permissions or [])
    inherited = set(role.permissions or []) if role is not None else set()

    return ProjectMemberView(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role_id=membership.role_id,
        role_name=role.name if role is not None else None,
        scope="own" if membership.scope == "own" else "all",
        permissions=sorted(direct),
        effective_permissions=sorted(inherited | direct),
        disabled=user.disabled,
    )
