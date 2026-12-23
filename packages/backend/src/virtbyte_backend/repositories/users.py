"""
Storing and reading users and their project memberships.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.identity_inputs import MembershipAssignment, UserIdentityInput
from virtbyte_backend.models import BrowserSession, CustomRole, IdentityEvent, IdentityUser, ProjectMembership

__all__ = ["MembershipGrants", "UserRepository"]

MAX_MEMBERSHIPS_PER_USER: Final[int] = 1001


@dataclass(frozen=True, slots=True)
class MembershipGrants:
    """
    Resolved project roles, scopes, direct permissions, and effective permissions for a user.
    """

    role_ids: dict[UUID, UUID | None]
    role_names: dict[UUID, str | None]
    scopes: dict[UUID, str]
    direct_permissions: dict[UUID, frozenset[str]]
    effective_permissions: dict[UUID, frozenset[str]]


class UserRepository:
    """
    Queries and writes of ``identity_users`` and ``project_memberships``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def get(self, user_id: UUID) -> IdentityUser | None:
        """
        Return a user, or ``None``.

        :param user_id: the user.
        :return: A user, or ``None``.
        """
        return await self._session.get(IdentityUser, user_id)

    async def find_by_login(self, login: str) -> IdentityUser | None:
        """
        Return a user whose ``username`` or ``email`` matches ``login`` (case-insensitive).

        :param login: username or email address entered at sign-in.
        :return: A user whose ``username`` or ``email`` matches ``login`` (case-insensitive).
        """
        key = login.strip().lower()
        statement = select(IdentityUser).where(
            or_(func.lower(IdentityUser.username) == key, func.lower(IdentityUser.email) == key)
        )
        return await self._session.scalar(statement)

    async def find_by_username(self, username: str) -> IdentityUser | None:
        """
        Return a user whose ``username`` matches ignoring case.

        :param username: the username to check.
        :return: A user whose ``username`` matches ignoring case.
        """
        statement = select(IdentityUser).where(func.lower(IdentityUser.username) == username.strip().lower())
        return await self._session.scalar(statement)

    def add(self, user: IdentityUser) -> IdentityUser:
        """
        Stage a new ``IdentityUser`` for persistence.

        :param user: the user record to insert.
        """
        self._session.add(user)
        return user

    async def remove_user(self, user_id: UUID) -> None:
        """
        Delete a user and their sessions/memberships, preserving audit events.

        :param user_id: the user to delete.
        """
        await self._session.execute(delete(BrowserSession).where(BrowserSession.user_id == user_id))
        await self._session.execute(delete(ProjectMembership).where(ProjectMembership.user_id == user_id))
        await self._session.execute(update(IdentityEvent).where(IdentityEvent.user_id == user_id).values(user_id=None))
        await self._session.execute(delete(IdentityUser).where(IdentityUser.id == user_id))

    async def lock_shared(self, user_id: UUID) -> IdentityUser | None:
        """
        Return a user and hold a shared row lock, so their authority cannot change until the transaction ends.

        :param user_id: the user.
        :return: A user and hold a shared row lock, so their authority cannot change until the transaction ends.
        """
        statement = select(IdentityUser).where(IdentityUser.id == user_id)
        return await self._session.scalar(statement.with_for_update(read=True))

    async def all(self) -> list[IdentityUser]:
        """
        Return every user, oldest first.

        :return: Every user, oldest first.
        """
        statement = select(IdentityUser).order_by(IdentityUser.created_at)
        return list((await self._session.scalars(statement)).all())

    async def all_memberships(self) -> list[ProjectMembership]:
        """
        Return every project membership row across all users.

        :return: Every project membership row across all users.
        """
        statement = select(ProjectMembership)
        return list((await self._session.scalars(statement)).all())

    async def upsert(self, identity: UserIdentityInput) -> IdentityUser:
        """
        Register a user or refresh profile fields of a known one.

        :param identity: provider identity, profile, and platform authority grant.
        """
        update_fields: dict[str, object] = {"display_name": identity.display_name}
        if identity.email is not None:
            update_fields["email"] = identity.email

        if identity.grant_platform_admin:
            update_fields["platform_admin"] = True

        statement = (
            insert(IdentityUser)
            .values(
                issuer=identity.issuer,
                subject=identity.subject,
                display_name=identity.display_name,
                email=identity.email,
                platform_admin=identity.grant_platform_admin,
            )
            .on_conflict_do_update(index_elements=["issuer", "subject"], set_=update_fields)
            .returning(IdentityUser)
        )
        return (await self._session.execute(statement)).scalar_one()

    async def role_map(self) -> dict[UUID, CustomRole]:
        """
        Return all ``CustomRole`` rows keyed by role UUID.

        :return: All ``CustomRole`` rows keyed by role UUID.
        """
        rows = (await self._session.scalars(select(CustomRole))).all()
        return {row.id: row for row in rows}

    async def find_role_by_ref(self, ref: str) -> CustomRole | None:
        """
        Resolve a ``CustomRole`` by UUID string or case-insensitive name.

        :param ref: role UUID or exact role name.
        :return: A ``CustomRole`` by UUID string or case-insensitive name.
        """
        try:
            role_id = UUID(ref.strip())
        except ValueError:
            statement = select(CustomRole).where(func.lower(CustomRole.name) == ref.strip().lower())
            return await self._session.scalar(statement)

        return await self._session.get(CustomRole, role_id)

    async def roles(self, user_id: UUID) -> dict[UUID, UUID | None]:
        """
        Return the user's assigned ``role_id`` in each project they belong to.

        :param user_id: the user.
        :return: The user's assigned ``role_id`` in each project they belong to.
        """
        memberships = await self.memberships(user_id)
        return {m.project_id: m.role_id for m in memberships}

    async def memberships(self, user_id: UUID) -> list[ProjectMembership]:
        """
        Return the user's ``ProjectMembership`` rows.

        :param user_id: the user.
        :return: The user's ``ProjectMembership`` rows.
        """
        statement = (
            select(ProjectMembership).where(ProjectMembership.user_id == user_id).limit(MAX_MEMBERSHIPS_PER_USER)
        )
        return list((await self._session.scalars(statement)).all())

    async def membership_grants(self, user_id: UUID) -> MembershipGrants:
        """
        Load project role IDs/names, scopes, direct permissions, and effective permissions in one query.

        :param user_id: the user.
        :return: Project role IDs/names, scopes, direct permissions, and effective permissions in one query.
        """
        statement = (
            select(ProjectMembership, CustomRole.name, CustomRole.permissions)
            .outerjoin(CustomRole, CustomRole.id == ProjectMembership.role_id)
            .where(ProjectMembership.user_id == user_id)
            .limit(MAX_MEMBERSHIPS_PER_USER)
        )
        rows = (await self._session.execute(statement)).all()

        role_ids: dict[UUID, UUID | None] = {}
        role_names: dict[UUID, str | None] = {}
        scopes: dict[UUID, str] = {}
        direct_permissions: dict[UUID, frozenset[str]] = {}
        effective_permissions: dict[UUID, frozenset[str]] = {}

        for membership, role_name, role_perms in rows:
            pid = membership.project_id
            direct = frozenset(membership.permissions or [])
            inherited = frozenset(role_perms or [])

            role_ids[pid] = membership.role_id
            role_names[pid] = role_name
            scopes[pid] = membership.scope
            direct_permissions[pid] = direct
            effective_permissions[pid] = direct | inherited

        return MembershipGrants(
            role_ids=role_ids,
            role_names=role_names,
            scopes=scopes,
            direct_permissions=direct_permissions,
            effective_permissions=effective_permissions,
        )

    async def set_role(self, user_id: UUID, project_id: UUID, assignment: MembershipAssignment) -> None:
        """
        Insert or replace a user's project membership.

        :param user_id: the user.
        :param project_id: the project.
        :param assignment: role ID, visibility scope and direct permissions.
        """
        clean_perms = sorted(set(assignment.permissions))
        statement = (
            insert(ProjectMembership)
            .values(
                user_id=user_id,
                project_id=project_id,
                role_id=assignment.role_id,
                scope=assignment.scope,
                permissions=clean_perms,
            )
            .on_conflict_do_update(
                index_elements=["project_id", "user_id"],
                set_={"role_id": assignment.role_id, "scope": assignment.scope, "permissions": clean_perms},
            )
        )
        await self._session.execute(statement)

    async def remove_role(self, user_id: UUID, project_id: UUID) -> None:
        """
        Delete one membership, if it exists.

        :param user_id: the user.
        :param project_id: the project.
        """
        statement = delete(ProjectMembership).where(
            ProjectMembership.user_id == user_id, ProjectMembership.project_id == project_id
        )
        await self._session.execute(statement)
