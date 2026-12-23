"""
Who is acting, and what their permission grants and resource scope allow.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from virtbyte_backend.domain.permissions import OPERATE_CAPABILITIES

__all__ = ["LOCAL_OPERATOR", "OPERATE_CAPABILITIES", "Permission", "Principal", "ResourceScope"]


class ResourceScope(StrEnum):
    """
    Controls whether a project member sees all project resources or only their own and shared ones.
    """

    ALL = "all"
    OWN = "own"


class Permission(StrEnum):
    """
    Coarse project capability tier derived from a member's effective permissions.
    """

    VIEW = "view"
    OPERATE = "operate"


@dataclass(frozen=True, slots=True)
class Principal:
    """
    The authenticated actor of a request.

    ``user_id`` is ``None`` only for the local operator, who is the OS user of the
    machine and has platform authority.
    """

    user_id: UUID | None
    display_name: str
    platform_admin: bool
    permissions: Mapping[UUID, frozenset[str]] = field(default_factory=dict)
    scopes: Mapping[UUID, ResourceScope] = field(default_factory=dict)
    role_ids: Mapping[UUID, UUID | None] = field(default_factory=dict)
    role_names: Mapping[UUID, str | None] = field(default_factory=dict)
    direct_permissions: Mapping[UUID, frozenset[str]] = field(default_factory=dict)

    @property
    def actor(self) -> str:
        """
        The stable label that audit records carry for this principal.
        """
        if self.user_id is None:
            return "local-operator"

        return f"user:{self.user_id}"

    def has_project(self, project_id: UUID) -> bool:
        """
        Return ``True`` when the principal belongs to ``project_id`` or is a platform admin.

        :param project_id: target project UUID.
        :return: ``True`` when the principal belongs to ``project_id`` or is a platform admin.
        """
        return self.platform_admin or project_id in self.permissions or project_id in self.role_ids

    def scope_for(self, project_id: UUID) -> ResourceScope:
        """
        Return the caller's resource visibility scope in ``project_id``.

        :param project_id: target project UUID.
        :return: The caller's resource visibility scope in ``project_id``.
        """
        if self.platform_admin or self.has_project_capability(project_id, "member.manage"):
            return ResourceScope.ALL

        return self.scopes.get(project_id, ResourceScope.ALL)

    def is_scoped_to_own(self, project_id: UUID) -> bool:
        """
        Return ``True`` when the caller may only list and access owned or explicitly shared objects.

        :param project_id: target project UUID.
        :return: ``True`` when the caller may only list and access owned or explicitly shared objects.
        """
        return self.user_id is not None and self.scope_for(project_id) == ResourceScope.OWN

    def project_permissions(self, project_id: UUID) -> frozenset[str]:
        """
        Return effective permission keys granted by role and direct membership grants in ``project_id``.

        :param project_id: target project UUID.
        :return: Effective permission keys granted by role and direct membership grants in ``project_id``.
        """
        return self.permissions.get(project_id, frozenset())

    def has_project_capability(self, project_id: UUID, capability: str) -> bool:
        """
        Return ``True`` if the caller holds ``capability`` via platform admin, role, or direct user permissions.

        :param project_id: target project UUID.
        :param capability: catalog permission string (for example ``vm.provision``).
        :return: ``True`` if the caller holds ``capability`` via platform admin, role, or direct user permissions.
        """
        if self.platform_admin:
            return True

        return capability in self.project_permissions(project_id)

    def has_any_capability(self, *capabilities: str) -> bool:
        """
        Return ``True`` when the caller is a platform admin or holds at least one capability in any project.

        :param capabilities: one or more catalog permission strings.
        :return: ``True`` when the caller is a platform admin or holds at least one capability in any project.
        """
        if self.platform_admin:
            return True

        wanted = frozenset(capabilities)
        return any(bool(perms & wanted) for perms in self.permissions.values())

    def can(self, project_id: UUID, permission: Permission) -> bool:
        """
        Tell whether the principal holds coarse ``permission`` in ``project_id``.

        :param project_id: the project being accessed.
        :param permission: view or operate capability check.
        """
        if self.platform_admin:
            return True

        if not self.has_project(project_id):
            return False

        perms = self.project_permissions(project_id)
        if permission == Permission.VIEW:
            return bool(perms)

        return bool(perms & OPERATE_CAPABILITIES)


LOCAL_OPERATOR = Principal(user_id=None, display_name="Local operator", platform_admin=True)
