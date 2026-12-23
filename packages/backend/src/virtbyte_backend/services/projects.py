"""
Reading and creating projects, project memberships, resource ownership, and object-level RBAC.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.enterprise import MembershipAccess, ObjectAcl, evaluate_object_access
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.errors import (
    DuplicateError,
    ProjectExistsError,
    ProjectForbiddenError,
    ProjectNotFoundError,
)
from virtbyte_backend.models import Project
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.enterprise import ObjectPermissionView
from virtbyte_backend.schemas.pagination import ProjectPageParams
from virtbyte_backend.schemas.projects import (
    ProjectCreate,
    ProjectMemberUpdate,
    ProjectMemberView,
    ProjectPage,
    ProjectView,
    ResourceOwnershipTransfer,
    ResourceOwnershipView,
)
from virtbyte_backend.services.enterprise.access import (
    ProjectAccessCoordinator,
    filter_visible_acls,
    list_members_view,
)

__all__ = ["ProjectService"]


class ProjectService:
    """
    Project queries, commands, membership administration, ownership, and resource RBAC.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        """
        self._access = ProjectAccessCoordinator(session)
        self._projects = ProjectRepository(session)
        self._audit = AuditRepository(session)
        self._ownership = OwnershipRepository(session)
        self._users = UserRepository(session)

    async def list_visible(self, principal: Principal, *, page: ProjectPageParams) -> ProjectPage:
        """
        Return a page of the projects the principal may see, ordered by id.

        :param principal: who is asking.
        :param page: cursor and requested page size.
        :return: A page of the projects the principal may see, ordered by id.
        """
        member = None if principal.platform_admin else principal.user_id
        rows = await self._projects.page(member=member, after=page.after, limit=page.fetch_limit)
        return ProjectPage.from_items([ProjectView.model_validate(project) for project in rows], page.limit)

    async def get_visible(self, principal: Principal, project_id: UUID) -> ProjectView:
        """
        Return one project the principal may see.

        :param principal: who is asking.
        :param project_id: the project.
        :raises ProjectNotFoundError: if it does not exist or is not visible.
        :return: One project the principal may see.
        """
        return ProjectView.model_validate(await self._visible(principal, project_id))

    async def require_permission(self, principal: Principal, project_id: UUID, permission: Permission) -> None:
        """
        Require that the principal may see the project and holds the permission there.

        :param principal: who is asking.
        :param project_id: the project.
        :param permission: what the principal wants to do.
        :raises ProjectNotFoundError: if it does not exist or is not visible.
        :raises ProjectForbiddenError: if it is visible but the permission is missing.
        """
        await self._visible(principal, project_id)
        if not principal.can(project_id, permission):
            raise ProjectForbiddenError(str(project_id))

    async def require_capability(self, principal: Principal, project_id: UUID, capability: str) -> None:
        """
        Require project visibility and a fine-grained catalog capability via role or custom role.

        :param principal: who is asking.
        :param project_id: target project UUID.
        :param capability: catalog permission string (for example ``vm.provision``).
        :raises ProjectNotFoundError: if project is invisible.
        :raises ProjectForbiddenError: if the capability is missing.
        """
        await self._visible(principal, project_id)
        if not principal.has_project_capability(project_id, capability):
            raise ProjectForbiddenError(str(project_id))

    async def require_resource_permission(
        self, principal: Principal, resource: ResourceRef, access: ResourcePermission
    ) -> None:
        """
        Enforce membership, access scope, ownership, custom role, and object ACL permissions on a resource.

        :param principal: authenticated principal.
        :param resource: project-scoped object identity.
        :param access: requested permission and ownership facts.
        :raises ProjectForbiddenError: if the caller is denied access.
        :raises ProjectNotFoundError: if the project does not exist or is invisible.
        """
        project_id = resource.project_id
        required_permission = access.permission
        if principal.platform_admin:
            return

        if access.missing_as_forbidden and not principal.has_project(project_id):
            raise ProjectForbiddenError(str(project_id))

        await self._visible(principal, project_id)
        is_member_admin_with_cap = principal.has_project_capability(
            project_id, "member.manage"
        ) and principal.has_project_capability(project_id, required_permission)
        if is_member_admin_with_cap:
            return

        resolved_owner = access.owner_user_id
        if not access.owner_known:
            exists, resolved_owner = await self._ownership.resource_owner(project_id, resource.kind, resource.id)
            if not exists:
                if not principal.has_project_capability(project_id, required_permission):
                    raise ProjectForbiddenError(str(project_id))

                return

        custom_perms: list[str] = []
        direct_perms: list[str] = []
        if principal.user_id is not None:
            custom_perms, direct_perms = await self._ownership.user_object_acl_permissions(
                principal.user_id, project_id, resource.kind, resource.id
            )

        allowed = evaluate_object_access(
            required_permission,
            MembershipAccess(
                is_platform_admin=principal.platform_admin,
                permissions=principal.project_permissions(project_id),
                is_owner=principal.user_id is not None and resolved_owner == principal.user_id,
                resource_scope=principal.scope_for(project_id).value,
            ),
            ObjectAcl(custom_perms, direct_perms),
        )
        if not allowed:
            raise ProjectForbiddenError(str(project_id))

    async def visible_resource_ids(
        self, principal: Principal, project_id: UUID, resource_kind: str
    ) -> set[UUID] | None:
        """
        Return explicitly ACL-shared resource UUIDs when ``principal`` is restricted to ``own`` scope.

        Returns ``None`` when the caller sees all resources in ``project_id``.

        :param principal: authenticated principal.
        :param project_id: target project UUID.
        :param resource_kind: ACL resource kind.
        :return: Explicitly ACL-shared resource UUIDs when ``principal`` is restricted to ``own`` scope.
        """
        if principal.user_id is None or not principal.is_scoped_to_own(project_id):
            return None

        return await self._ownership.visible_acl_resource_ids(project_id, principal.user_id, resource_kind)

    async def require_acl_manager(
        self,
        principal: Principal,
        project_id: UUID,
        resource_kind: str,
        resource_id: UUID,
    ) -> None:
        """
        Require platform admin, project admin, or ownership of the target resource to edit its ACLs.

        :param principal: authenticated principal.
        :param project_id: project UUID.
        :param resource_kind: target resource kind.
        :param resource_id: target resource UUID.
        :raises ProjectForbiddenError: if the caller cannot manage ACLs for that object.
        """
        if principal.platform_admin:
            return

        if not principal.has_project(project_id):
            raise ProjectForbiddenError(str(project_id))

        await self._visible(principal, project_id)
        if principal.has_project_capability(project_id, "member.manage"):
            return

        exists, owner_id = await self._ownership.resource_owner(project_id, resource_kind, resource_id)
        if not exists:
            raise ProjectForbiddenError(str(project_id))

        is_owner = principal.user_id is not None and owner_id == principal.user_id
        has_acl_cap = principal.has_project_capability(project_id, "acl.share")
        if not is_owner and not has_acl_cap:
            raise ProjectForbiddenError(str(project_id))

    async def visible_acls(
        self,
        principal: Principal,
        project_id: UUID,
        entries: list[ObjectPermissionView],
    ) -> list[ObjectPermissionView]:
        """
        Filter project ACL entries to entries relevant to ``principal`` when scoped to own resources.

        :param principal: authenticated principal.
        :param project_id: project UUID.
        :param entries: raw project ACL entries.
        """
        return await filter_visible_acls(self._ownership, principal, project_id, entries)

    async def list_members(self, principal: Principal, project_id: UUID) -> list[ProjectMemberView]:
        """
        List all members in ``project_id`` along with their role, visibility scope, and custom role.

        :param principal: authenticated caller (must hold ``VIEW`` permission in ``project_id``).
        :param project_id: target project UUID.
        :return: All members in ``project_id`` along with their role, visibility scope, and custom role.
        """
        await self.require_permission(principal, project_id, Permission.VIEW)
        return await list_members_view(self._ownership, project_id)

    async def update_member(
        self,
        principal: Principal,
        project_id: UUID,
        user_id: UUID,
        body: ProjectMemberUpdate,
    ) -> ProjectMemberView:
        """
        Assign or update a project member's role, visibility scope, and optional custom role.

        :param principal: platform admin or ``project-admin`` of ``project_id``.
        :param project_id: target project UUID.
        :param user_id: target member user UUID.
        :param body: updated role, scope, and optional custom role ID.
        """
        await self._require_project_admin(principal, project_id)
        return await self._access.update_member(principal, project_id, user_id, body)

    async def remove_member(self, principal: Principal, project_id: UUID, user_id: UUID) -> None:
        """
        Remove a user's membership from ``project_id``.

        :param principal: platform admin or ``project-admin``.
        :param project_id: project UUID.
        :param user_id: target member UUID.
        """
        await self._require_project_admin(principal, project_id)
        await self._users.remove_role(user_id, project_id)
        self._audit.identity_event(
            actor=principal.actor, action="member.remove", user_id=user_id, project_id=project_id
        )

    async def transfer_ownership(
        self,
        principal: Principal,
        project_id: UUID,
        body: ResourceOwnershipTransfer,
    ) -> ResourceOwnershipView:
        """
        Transfer resource ownership to ``body.owner_user_id`` (allowed for admins and current owners).

        :param principal: acting caller.
        :param project_id: project UUID.
        :param body: target resource descriptor and destination user UUID.
        """
        await self._visible(principal, project_id)
        return await self._access.transfer_owner(principal, project_id, body)

    async def create(self, principal: Principal, new: ProjectCreate) -> ProjectView:
        """
        Create a project and audit it in the same transaction.

        :param principal: the platform admin creating it.
        :param new: the project's attributes.
        :raises ProjectExistsError: if the name is taken.
        """
        project = Project(**new.model_dump())
        try:
            await self._projects.add(project)
            self._audit.identity_event(actor=principal.actor, action="project.create", project_id=project.id)
        except DuplicateError as error:
            raise ProjectExistsError(new.name) from error

        return ProjectView.model_validate(project)

    async def _require_project_admin(self, principal: Principal, project_id: UUID) -> None:
        """
        Ensure ``principal`` is a platform admin or ``project-admin`` of ``project_id``.

        :param principal: authenticated caller.
        :param project_id: project UUID.
        :raises ProjectForbiddenError: if lacking admin authority.
        """
        if principal.platform_admin:
            return

        if not principal.has_project_capability(project_id, "member.manage"):
            raise ProjectForbiddenError(str(project_id))

        await self._visible(principal, project_id)

    async def _visible(self, principal: Principal, project_id: UUID) -> Project:
        """
        Return a project the principal may see.

        :param principal: who is asking.
        :param project_id: the project.
        :raises ProjectNotFoundError: if it does not exist or is not visible.
        :return: A project the principal may see.
        """
        if not principal.has_project(project_id):
            raise ProjectNotFoundError(str(project_id))

        project = await self._projects.get(project_id)
        if project is None:
            raise ProjectNotFoundError(str(project_id))

        return project
