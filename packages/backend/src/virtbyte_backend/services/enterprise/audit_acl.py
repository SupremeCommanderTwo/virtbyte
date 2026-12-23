"""
Custom RBAC roles, object ACL evaluation, and unified audit log exports.
"""

from datetime import datetime
from uuid import UUID

from virtbyte_backend.domain.enterprise import (
    PERMISSION_CATALOG,
    MembershipAccess,
    ObjectAcl,
    evaluate_object_access,
    serialize_audit_csv,
)
from virtbyte_backend.domain.list_queries import DEFAULT_AUDIT_PAGE_SIZE
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.errors import DuplicateError, InvalidRequestError, ProjectNotFoundError
from virtbyte_backend.models import CustomRole, ObjectPermission
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.enterprise import (
    AuditExportRecord,
    CustomRoleCreate,
    CustomRoleUpdate,
    CustomRoleView,
    ObjectPermissionCreate,
    ObjectPermissionView,
)

__all__ = ["VALID_PERMISSIONS", "AuditAclCoordinator"]

VALID_PERMISSIONS = frozenset(PERMISSION_CATALOG)


class AuditAclCoordinator:
    """
    Handles custom RBAC roles, per-object ACL grants/checks, and audit log exports.
    """

    def __init__(self, enterprise: EnterpriseRepository, users: UserRepository, audit: AuditRepository) -> None:
        """
        Initialise the coordinator with request-scoped repositories.

        :param enterprise: enterprise identity and audit repository.
        :param users: local user repository.
        :param audit: audit trail writer.
        """
        self._enterprise = enterprise
        self._users = users
        self._audit = audit

    async def list_roles(self) -> list[CustomRoleView]:
        """
        List custom RBAC roles.

        :return: The list of custom RBAC roles.
        """
        return [CustomRoleView.of(role) for role in await self._enterprise.list_roles()]

    async def create_role(self, body: CustomRoleCreate, *, actor: str) -> CustomRoleView:
        """
        Define a custom RBAC role validated against the platform permission catalog.

        :param body: role name, description and permissions list.
        :param actor: acting platform admin label.
        """
        unknown = [p for p in body.permissions if p not in VALID_PERMISSIONS]
        if unknown:
            raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

        role = CustomRole(
            name=body.name.strip(),
            description=body.description.strip(),
            permissions=sorted(set(body.permissions)),
        )
        try:
            await self._enterprise.add_role(role)
        except DuplicateError as error:
            raise InvalidRequestError(f"custom role {body.name!r} already exists") from error

        self._audit.identity_event(actor=actor, action="identity.role.create")
        return CustomRoleView.of(role)

    async def update_role(self, role_id: UUID, body: CustomRoleUpdate, *, actor: str) -> CustomRoleView:
        """
        Update an existing custom RBAC role's name, description, and granted permissions.

        :param role_id: custom role UUID.
        :param body: updated name, description, and permission keys.
        :param actor: acting platform admin label.
        :raises InvalidRequestError: if missing, contains unknown permissions, or collides on name.
        """
        role = await self._enterprise.get_role(role_id)
        if role is None:
            raise InvalidRequestError("custom role not found")

        unknown = [p for p in body.permissions if p not in VALID_PERMISSIONS]
        if unknown:
            raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

        role.name = body.name.strip()
        role.description = body.description.strip()
        role.permissions = sorted(set(body.permissions))
        try:
            await self._enterprise.flush()
        except DuplicateError as error:
            raise InvalidRequestError(f"custom role {body.name!r} already exists") from error

        self._audit.identity_event(actor=actor, action="identity.role.update")
        return CustomRoleView.of(role)

    async def delete_role(self, role_id: UUID, *, actor: str) -> None:
        """
        Delete a custom RBAC role.

        :param role_id: role UUID.
        :param actor: acting platform admin label.
        """
        role = await self._enterprise.get_role(role_id)
        if role is None:
            raise InvalidRequestError("custom role not found")

        await self._enterprise.delete_role(role)
        self._audit.identity_event(actor=actor, action="identity.role.delete")

    async def list_object_permissions(
        self, project_id: UUID, *, resource_kind: str | None = None, resource_id: UUID | None = None
    ) -> list[ObjectPermissionView]:
        """
        List fine-grained object ACLs inside a project.

        :param project_id: project UUID.
        :param resource_kind: optional resource type filter.
        :param resource_id: optional resource UUID filter.
        :return: The list of fine-grained object ACLs inside a project.
        """
        rows = await self._enterprise.list_object_permissions(
            project_id, resource_kind=resource_kind, resource_id=resource_id
        )
        return [ObjectPermissionView.of(entry) for entry in rows]

    async def grant_object_permission(
        self, project_id: UUID, body: ObjectPermissionCreate, *, actor: str
    ) -> ObjectPermissionView:
        """
        Grant explicit per-object permissions or assign a custom role on one resource.

        :param project_id: project UUID.
        :param body: target user, resource kind/id and custom role/permissions.
        :param actor: acting admin label.
        """
        if await self._enterprise.get_project(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        if await self._users.get(body.subject_user_id) is None:
            raise InvalidRequestError("subject user not found")

        unknown = [p for p in body.permissions if p not in VALID_PERMISSIONS]
        if unknown:
            raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

        if body.role_id is None and not body.permissions:
            raise InvalidRequestError("specify role_id or non-empty permissions")

        missing_role = body.role_id is not None and await self._enterprise.get_role(body.role_id) is None
        if missing_role:
            raise InvalidRequestError("referenced custom role not found")

        entry = ObjectPermission(
            project_id=project_id,
            subject_user_id=body.subject_user_id,
            resource_kind=body.resource_kind,
            resource_id=body.resource_id,
            role_id=body.role_id,
            permissions=sorted(set(body.permissions)),
        )
        await self._enterprise.add_object_permission(entry)
        self._audit.identity_event(
            actor=actor, action="identity.object_acl.grant", user_id=body.subject_user_id, project_id=project_id
        )
        return ObjectPermissionView.of(entry)

    async def revoke_object_permission(self, project_id: UUID, acl_id: UUID, *, actor: str) -> None:
        """
        Revoke one per-object ACL assignment.

        :param project_id: owning project UUID.
        :param acl_id: ACL entry UUID.
        :param actor: acting admin label.
        """
        entry = await self._enterprise.get_object_permission(acl_id)
        if entry is None or entry.project_id != project_id:
            raise InvalidRequestError("object permission entry not found")

        await self._enterprise.delete_object_permission(entry)
        self._audit.identity_event(
            actor=actor, action="identity.object_acl.revoke", user_id=entry.subject_user_id, project_id=project_id
        )

    async def has_object_permission(
        self, principal: Principal, resource: ResourceRef, access: ResourcePermission
    ) -> bool:
        """
        Evaluate whether ``principal`` holds ``required_permission`` on ``(resource_kind, resource_id)``.

        :param principal: authenticated principal.
        :param resource: project-scoped object identity.
        :param access: requested permission and ownership facts.
        """
        project_id = resource.project_id
        required_permission = access.permission
        if principal.platform_admin:
            return True

        is_owner = principal.user_id is not None and access.owner_user_id == principal.user_id
        custom_perms, direct_perms = await self._user_acl_permissions(
            principal.user_id, project_id, resource.kind, resource.id
        )
        return evaluate_object_access(
            required_permission,
            MembershipAccess(
                is_platform_admin=principal.platform_admin,
                permissions=principal.project_permissions(project_id),
                is_owner=is_owner,
                resource_scope=principal.scope_for(project_id).value,
            ),
            ObjectAcl(custom_perms, direct_perms),
        )

    async def export_audit(
        self,
        *,
        since: datetime | None = None,
        actor: str | None = None,
        project_id: UUID | None = None,
        limit: int = DEFAULT_AUDIT_PAGE_SIZE,
    ) -> list[AuditExportRecord]:
        """
        Collect and chronologically merge compute, identity and management audit trails.

        :param since: optional lower UTC timestamp bound.
        :param actor: optional exact actor string filter.
        :param project_id: optional project UUID filter.
        :param limit: per-stream row limit before merging.
        """
        capped = max(1, min(limit, 1000))
        compute_rows = await self._enterprise.compute_events_since(
            since=since, actor=actor, project_id=project_id, limit=capped
        )
        identity_rows = await self._enterprise.identity_events_since(
            since=since, actor=actor, project_id=project_id, limit=capped
        )
        if project_id is not None:
            mgmt_rows = []
        else:
            mgmt_rows = await self._enterprise.management_audits_since(since=since, actor=actor, limit=capped)

        merged: list[AuditExportRecord] = [
            AuditExportRecord(
                timestamp=c.recorded_at.isoformat(),
                source="compute",
                actor=c.actor,
                action=c.action,
                project_id=str(c.project_id),
                details=dict(c.details or {}),
            )
            for c in compute_rows
        ]
        merged.extend(
            AuditExportRecord(
                timestamp=i.recorded_at.isoformat(),
                source="identity",
                actor=i.actor,
                action=i.action,
                project_id=str(i.project_id) if i.project_id else None,
                details={"user_id": str(i.user_id)} if i.user_id else {},
            )
            for i in identity_rows
        )
        merged.extend(
            AuditExportRecord(
                timestamp=m.recorded_at.isoformat(),
                source="management",
                actor=m.actor,
                action=m.action,
                project_id=None,
                details=dict(m.details or {}),
            )
            for m in mgmt_rows
        )
        merged.sort(key=lambda item: item.timestamp, reverse=True)
        return merged[:capped]

    async def export_audit_csv(
        self,
        *,
        since: datetime | None = None,
        actor: str | None = None,
        project_id: UUID | None = None,
        limit: int = DEFAULT_AUDIT_PAGE_SIZE,
    ) -> str:
        """
        Return formula-safe RFC 4180 CSV text for matching audit records.

        :param since: optional lower UTC timestamp bound.
        :param actor: optional exact actor string filter.
        :param project_id: optional project UUID filter.
        :param limit: maximum merged records to serialize.
        :return: Formula-safe RFC 4180 CSV text for matching audit records.
        """
        records = await self.export_audit(since=since, actor=actor, project_id=project_id, limit=limit)
        return serialize_audit_csv([r.model_dump() for r in records])

    async def _user_acl_permissions(
        self, user_id: UUID | None, project_id: UUID, resource_kind: str, resource_id: UUID
    ) -> tuple[list[str], list[str]]:
        """
        Collect custom-role and direct ACL permissions for ``user_id`` on one resource.

        :param user_id: authenticated user UUID, or ``None``.
        :param project_id: owning project UUID.
        :param resource_kind: resource type string.
        :param resource_id: target object UUID.
        """
        if user_id is None:
            return [], []

        custom_perms: list[str] = []
        direct_perms: list[str] = []
        acls = await self._enterprise.list_object_permissions(
            project_id, resource_kind=resource_kind, resource_id=resource_id
        )
        for acl in acls:
            if acl.subject_user_id != user_id:
                continue

            direct_perms.extend(acl.permissions or [])
            if acl.role_id is None:
                continue

            role = await self._enterprise.get_role(acl.role_id)
            if role is not None:
                custom_perms.extend(role.permissions or [])

        return custom_perms, direct_perms
