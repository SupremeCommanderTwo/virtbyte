"""
User account lifecycle, profile updates, and project role assignment coordinator.
"""

from typing import Final
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.permissions import PERMISSION_CATALOG
from virtbyte_backend.domain.principals import Principal, ResourceScope
from virtbyte_backend.errors import (
    IdentityError,
    InvalidCredentialsError,
    InvalidRequestError,
    UserConflictError,
    UserNotFoundError,
)
from virtbyte_backend.models import CustomRole, IdentityUser, ProjectMembership
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.sessions import SessionRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.identity import (
    ProjectRoleView,
    SupportedLocale,
    UserAdminUpdateRequest,
    UserCreateRequest,
    UserLocaleUpdate,
    UserProfileUpdate,
    UserProfileView,
)
from virtbyte_backend.security.passwords import hash_password, verify_password
from virtbyte_backend.services.identity.profiles import (
    apply_admin_fields,
    apply_profile_fields,
    clean_optional,
    describe_authority,
    describe_membership,
    profile_view,
    sync_project_roles,
    update_username_if_requested,
)

__all__ = ["LOCAL_ACCOUNT_ISSUER", "UserManagementCoordinator"]

LOCAL_ACCOUNT_ISSUER: Final[str] = "local://accounts"
VALID_USER_PERMISSIONS = frozenset(PERMISSION_CATALOG)


class UserManagementCoordinator:
    """
    Encapsulates local user CRUD, profile views, admin updates, and project membership changes.
    """

    def __init__(
        self,
        session: AsyncSession,
        users: UserRepository,
        sessions: SessionRepository,
        audit: AuditRepository,
    ) -> None:
        """
        Bind user, session, and audit repositories to a unit of work.

        :param session: request-scoped database session.
        :param users: identity user repository.
        :param sessions: browser session repository.
        :param audit: audit event recorder.
        """
        self._session = session
        self._users = users
        self._sessions = sessions
        self._audit = audit

    async def get_profile(self, principal: Principal) -> UserProfileView:
        """
        Return the signed-in caller's full profile view.

        :param principal: authenticated principal.
        :raises UserNotFoundError: if the user record was deleted.
        :return: The signed-in caller's full profile view.
        """
        if principal.user_id is None:
            return _local_profile(principal)

        user = await self._users.get(principal.user_id)
        if user is None:
            raise UserNotFoundError(str(principal.user_id))

        memberships = await self._users.memberships(user.id)
        roles_by_id = await self._users.role_map()
        return profile_view(user, memberships, roles_by_id)

    async def update_self_profile(
        self, user_id: UUID | None, body: UserProfileUpdate, *, actor: str
    ) -> UserProfileView:
        """
        Update profile fields and optional password for the currently signed-in user.

        :param user_id: signed-in user UUID.
        :param body: profile field updates and optional password change.
        :param actor: audit actor label.
        :raises IdentityError: if caller is loopback-only without a database user.
        :raises InvalidCredentialsError: if ``current_password`` does not match.
        :raises UserNotFoundError: if the user record does not exist.
        """
        if user_id is None:
            raise InvalidRequestError("sign in with a user account to edit profile")

        user = await self._users.get(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        apply_profile_fields(user, body)
        if body.new_password is not None:
            bad_current = user.password_hash is not None and not verify_password(
                body.current_password or "", user.password_hash
            )
            if bad_current:
                raise InvalidCredentialsError("current password is incorrect")

            user.password_hash = hash_password(body.new_password)

        self._audit.identity_event(actor=actor, action="user.profile.update", user_id=user.id)
        memberships = await self._users.memberships(user.id)
        roles_by_id = await self._users.role_map()
        return profile_view(user, memberships, roles_by_id)

    async def update_self_locale(
        self, user_id: UUID | None, locale: SupportedLocale | None, *, actor: str
    ) -> UserLocaleUpdate:
        """
        Persist only the caller's UI language preference.

        :param user_id: signed-in user UUID, or ``None`` for loopback-only operators.
        :param locale: target locale tag, or ``None`` to follow browser default.
        :param actor: audit actor label.
        :raises UserNotFoundError: if the user record was deleted.
        """
        if user_id is None:
            return UserLocaleUpdate(locale=locale)

        user = await self._users.get(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        user.locale = locale
        self._audit.identity_event(actor=actor, action="user.locale.update", user_id=user.id)
        return UserLocaleUpdate(locale=locale)

    async def list_user_profiles(self) -> list[UserProfileView]:
        """
        List every user account along with their project roles, oldest first.

        :return: The list of every user account along with their project roles, oldest first.
        """
        users = await self._users.all()
        memberships = await self._users.all_memberships()
        roles_by_id = await self._users.role_map()
        by_user: dict[UUID, list[ProjectMembership]] = {}
        for membership in memberships:
            by_user.setdefault(membership.user_id, []).append(membership)

        return [profile_view(user, by_user.get(user.id, []), roles_by_id) for user in users]

    async def create_local_user(self, body: UserCreateRequest, *, actor: str) -> UserProfileView:
        """
        Create a new local user account with password credentials and initial project roles.

        :param body: user details, password, and project roles.
        :param actor: audit actor label.
        :raises UserConflictError: if the username is already in use.
        """
        username = body.username.strip()
        if await self._users.find_by_username(username) is not None:
            raise UserConflictError(f"username '{username}' is already taken")

        await self._validate_role_entries(body.project_roles)

        user = IdentityUser(
            issuer=LOCAL_ACCOUNT_ISSUER,
            subject=f"local:{uuid4()}",
            username=username,
            display_name=body.display_name.strip(),
            full_name=clean_optional(body.full_name),
            email=clean_optional(body.email),
            job_title=clean_optional(body.job_title),
            avatar_url=clean_optional(body.avatar_url),
            bio=clean_optional(body.bio),
            timezone=body.timezone.strip() or "UTC",
            locale=body.locale,
            password_hash=hash_password(body.password),
            platform_admin=body.platform_admin,
        )
        self._users.add(user)
        await self._session.flush()

        for entry in body.project_roles:
            scope = ResourceScope(entry.scope).value
            await self.apply_role(
                user.id, entry.project_id, MembershipAssignment(entry.role_id, scope, entry.permissions)
            )

        self._audit.identity_event(actor=actor, action="user.create", user_id=user.id)
        memberships = await self._users.memberships(user.id)
        roles_by_id = await self._users.role_map()
        return profile_view(user, memberships, roles_by_id)

    async def admin_update_user(self, user_id: UUID, body: UserAdminUpdateRequest, *, actor: str) -> UserProfileView:
        """
        Update any user's profile, authority, password, or project memberships as platform admin.

        :param user_id: target user UUID.
        :param body: fields and memberships to update.
        :param actor: audit actor label.
        :raises UserConflictError: if updating ``username`` collides with another user.
        :raises UserNotFoundError: if the user does not exist.
        """
        user = await self._users.get(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        await update_username_if_requested(self._users, user, body.username)
        authority_changed = apply_admin_fields(user, body)

        if authority_changed:
            await self._sessions.end_all_of(user_id)

        if body.project_roles is not None:
            await self._validate_role_entries(body.project_roles)
            await sync_project_roles(self._users, user.id, body.project_roles)

        self._audit.identity_event(actor=actor, action="user.update", user_id=user.id)
        memberships = await self._users.memberships(user.id)
        roles_by_id = await self._users.role_map()
        return profile_view(user, memberships, roles_by_id)

    async def delete_user(self, user_id: UUID, *, acting_user_id: UUID | None, actor: str) -> None:
        """
        Remove a user account permanently, refusing self-deletion.

        :param user_id: target user UUID.
        :param acting_user_id: acting admin's user UUID, if session-backed.
        :param actor: audit actor label.
        :raises IdentityError: if attempting to delete the currently signed-in account.
        :raises UserNotFoundError: if the user does not exist.
        """
        if acting_user_id is not None and acting_user_id == user_id:
            raise InvalidRequestError("cannot delete the currently signed-in user")

        user = await self._users.get(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        await self._users.remove_user(user_id)
        self._audit.identity_event(actor=actor, action="user.delete", user_id=None)

    async def set_user(self, user_id: UUID, *, platform_admin: bool, disabled: bool, actor: str) -> None:
        """
        Change a user's authority, end their sessions and audit the change.

        :param user_id: the user to change.
        :param platform_admin: whether the user has platform authority afterwards.
        :param disabled: whether the user is blocked afterwards.
        :param actor: the audit label of whoever makes the change.
        :raises IdentityError: if the user does not exist.
        """
        user = await self._users.get(user_id)
        if user is None:
            raise IdentityError(f"unknown user {user_id}")

        user.platform_admin = platform_admin
        user.disabled = disabled
        await self._sessions.end_all_of(user_id)
        self._audit.identity_event(actor=actor, action=describe_authority(platform_admin, disabled), user_id=user_id)

    async def set_member(
        self,
        user_id: UUID,
        project_id: UUID,
        assignment: MembershipAssignment,
        *,
        actor: str,
    ) -> None:
        """
        Assign a custom role, visibility scope, and direct permissions in a project, or remove membership.

        :param user_id: the user.
        :param project_id: the project.
        :param assignment: role, visibility scope and direct grants.
        :param actor: the audit label of whoever makes the change.
        """
        unknown = [p for p in assignment.permissions if p not in VALID_USER_PERMISSIONS]
        if unknown:
            raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

        await self._validate_role_ids([assignment.role_id])
        await self.apply_role(user_id, project_id, assignment)
        self._audit.identity_event(
            actor=actor,
            action=describe_membership(assignment.role_id, bool(assignment.permissions)),
            user_id=user_id,
            project_id=project_id,
        )

    async def apply_role(
        self,
        user_id: UUID,
        project_id: UUID,
        assignment: MembershipAssignment,
    ) -> None:
        """
        Store a role and/or direct permissions, or remove membership when both are empty.

        :param user_id: the user.
        :param project_id: the project.
        :param assignment: role, visibility scope and direct grants.
        """
        if assignment.role_id is None and not assignment.permissions:
            await self._users.remove_role(user_id, project_id)
            return

        await self._users.set_role(user_id, project_id, assignment)

    async def _validate_role_entries(self, entries: list[ProjectRoleView]) -> None:
        """
        Validate custom role references and direct permission keys across project membership entries.

        :param entries: candidate membership configurations.
        :raises InvalidRequestError: if a role is missing, permissions are unknown, or entry has neither.
        """
        for entry in entries:
            unknown = [p for p in entry.permissions if p not in VALID_USER_PERMISSIONS]
            if unknown:
                raise InvalidRequestError(f"unknown permissions: {', '.join(unknown)}")

            if entry.role_id is None and not entry.permissions:
                raise InvalidRequestError("specify role_id or non-empty permissions for each project membership")

        await self._validate_role_ids([entry.role_id for entry in entries])

    async def _validate_role_ids(self, role_ids: list[UUID | None]) -> None:
        """
        Verify any non-null ``role_id`` references an existing custom role.

        :param role_ids: candidate custom role UUIDs from request payloads.
        :raises InvalidRequestError: if any referenced custom role does not exist.
        """
        for role_id in {rid for rid in role_ids if rid is not None}:
            if await self._session.get(CustomRole, role_id) is None:
                raise InvalidRequestError(f"referenced custom role {role_id} not found")


def _local_profile(principal: Principal) -> UserProfileView:
    """
    Render the loopback operator without a database account.

    :param principal: authenticated local operator.
    """
    return UserProfileView(
        id=None,
        username="local-operator",
        display_name=principal.display_name,
        full_name="Local Operator",
        email=None,
        job_title="Loopback Operator",
        avatar_url=None,
        bio=None,
        timezone="UTC",
        platform_admin=principal.platform_admin,
        disabled=False,
        issuer="local://operator",
        project_roles=[],
        created_at_unix_ms=None,
    )
