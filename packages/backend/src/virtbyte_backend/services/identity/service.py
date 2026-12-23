"""
Identity service facade coordinating browser sessions, sign-ins, and user administration.
"""

from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock, utc_now
from virtbyte_backend.domain.identity_inputs import MembershipAssignment, PendingLogin, UserIdentityInput
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.errors import InvalidCredentialsError, LoginCapacityError, UserDisabledError
from virtbyte_backend.models import BrowserSession, IdentityUser, OidcLogin
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.sessions import SessionRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.identity import (
    SupportedLocale,
    UserAdminUpdateRequest,
    UserCreateRequest,
    UserLocaleUpdate,
    UserProfileUpdate,
    UserProfileView,
)
from virtbyte_backend.security.passwords import verify_password
from virtbyte_backend.security.tokens import hash_token
from virtbyte_backend.services.identity.profiles import build_principal
from virtbyte_backend.services.identity.users import UserManagementCoordinator

__all__ = ["IdentityService"]

LOGIN_LIFETIME = timedelta(minutes=10)
MAX_PENDING_LOGINS: Final[int] = 1000


class IdentityService:
    """
    Sign-in state, sessions, users and memberships.
    """

    def __init__(self, session: AsyncSession, *, clock: Clock = utc_now) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param clock: the source of the current time; tests substitute their own.
        """
        self._session = session
        self._users = UserRepository(session)
        self._sessions = SessionRepository(session)
        self._audit = AuditRepository(session)

        self._clock = clock
        self._user_mgmt = UserManagementCoordinator(session, self._users, self._sessions, self._audit)

    async def start_login(self, login: PendingLogin) -> None:
        """
        Remember a sign-in that has started.

        :param login: browser-bound OIDC state, nonce and verifier.
        :raises LoginCapacityError: if too many sign-ins are already pending.
        """
        now = self._clock()
        await self._sessions.lock_login_admission()
        await self._sessions.purge_expired_logins(now)
        await self._require_login_capacity()

        self._sessions.add_login(
            OidcLogin(
                state_hash=hash_token(login.state),
                browser_hash=hash_token(login.browser_token),
                nonce=login.nonce,
                pkce_verifier=login.verifier,
                provider_id=login.provider_id,
                expires_at=now + LOGIN_LIFETIME,
            )
        )

    async def consume_login(self, *, state: str, browser_token: str) -> OidcLogin | None:
        """
        Take a pending sign-in, exactly once, if this browser started it.

        The removal is committed at once: a sign-in that fails afterwards, at the
        provider or for a disabled user, must still never be redeemable again.

        :param state: the ``state`` the callback carried.
        :param browser_token: the secret in the browser's login cookie.
        :return: the stored sign-in, or ``None`` if it is unknown, expired, bound to
            another browser or already used.
        """
        login = await self._sessions.take_login(
            state_hash=hash_token(state), browser_hash=hash_token(browser_token), now=self._clock()
        )
        await self._session.commit()
        return login

    async def open_session(self, identity: UserIdentityInput, token: str, expires_at: datetime) -> UUID:
        """
        Register the user if new and create a browser session.

        :param identity: provider identity, displayed profile and granted authority.
        :param token: random session token, whose hash is stored.
        :param expires_at: session expiry timestamp.
        :return: the user's identifier.
        :raises UserDisabledError: if the user was disabled.
        """
        user = await self._users.upsert(identity)
        _require_enabled(user)
        self._sessions.add(BrowserSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires_at))
        return user.id

    async def local_sign_in(
        self, *, username: str, password: str, token: str, expires_at: datetime
    ) -> tuple[IdentityUser, Principal]:
        """
        Verify username/email + password for a local user account and start a browser session.

        :param username: account username or email address.
        :param password: candidate plaintext password.
        :param token: random session cookie token; only its hash is stored.
        :param expires_at: UTC expiry timestamp for the browser session.
        :return: authenticated user record and resolved principal.
        :raises InvalidCredentialsError: if credentials are unknown or invalid.
        :raises UserDisabledError: if an administrator disabled the user.
        """
        user = await self._users.find_by_login(username)
        if user is None or user.password_hash is None:
            raise InvalidCredentialsError("invalid username or password")

        if not verify_password(password, user.password_hash):
            raise InvalidCredentialsError("invalid username or password")

        _require_enabled(user)
        self._sessions.add(BrowserSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires_at))
        grants = await self._users.membership_grants(user.id)
        principal = build_principal(
            user_id=user.id,
            display_name=user.display_name,
            platform_admin=user.platform_admin,
            grants=grants,
        )
        return user, principal

    async def principal_for_session(self, token: str) -> Principal | None:
        """
        Resolve a session cookie to the principal it authenticates.

        :param token: the cookie value the browser presented.
        :return: the principal with their current roles, or ``None`` if the session
            is unknown or expired or the user is disabled.
        """
        user = await self._sessions.user_of(hash_token(token), self._clock())
        if user is None:
            return None

        grants = await self._users.membership_grants(user.id)
        return build_principal(
            user_id=user.id,
            display_name=user.display_name,
            platform_admin=user.platform_admin,
            grants=grants,
        )

    async def get_user_record(self, user_id: UUID) -> IdentityUser | None:
        """
        Return a user row by primary key, if it exists.

        :param user_id: the user UUID.
        :return: A user row by primary key, if it exists.
        """
        return await self._users.get(user_id)

    async def get_profile(self, principal: Principal) -> UserProfileView:
        """
        Return the signed-in caller's full profile view.

        :param principal: authenticated principal.
        :raises UserNotFoundError: if the user record was deleted.
        :return: The signed-in caller's full profile view.
        """
        return await self._user_mgmt.get_profile(principal)

    async def update_self_profile(
        self, user_id: UUID | None, body: UserProfileUpdate, *, actor: str
    ) -> UserProfileView:
        """
        Update profile fields and optional password for the currently signed-in user.

        :param user_id: signed-in user UUID.
        :param body: profile field updates and optional password change.
        :param actor: audit actor label.
        """
        return await self._user_mgmt.update_self_profile(user_id, body, actor=actor)

    async def update_self_locale(
        self, user_id: UUID | None, locale: SupportedLocale | None, *, actor: str
    ) -> UserLocaleUpdate:
        """
        Persist only the caller's UI language preference.

        :param user_id: signed-in user UUID, or ``None`` for loopback operators.
        :param locale: target locale tag or ``None``.
        :param actor: audit actor label.
        """
        return await self._user_mgmt.update_self_locale(user_id, locale, actor=actor)

    async def list_user_profiles(self) -> list[UserProfileView]:
        """
        List every user account along with their project roles, oldest first.

        :return: The list of every user account along with their project roles, oldest first.
        """
        return await self._user_mgmt.list_user_profiles()

    async def create_local_user(self, body: UserCreateRequest, *, actor: str) -> UserProfileView:
        """
        Create a new local user account with password credentials and initial project roles.

        :param body: user details, password, and project roles.
        :param actor: audit actor label.
        """
        return await self._user_mgmt.create_local_user(body, actor=actor)

    async def admin_update_user(self, user_id: UUID, body: UserAdminUpdateRequest, *, actor: str) -> UserProfileView:
        """
        Update any user's profile, authority, password, or project memberships as platform admin.

        :param user_id: target user UUID.
        :param body: fields and memberships to update.
        :param actor: audit actor label.
        """
        return await self._user_mgmt.admin_update_user(user_id, body, actor=actor)

    async def delete_user(self, user_id: UUID, *, acting_user_id: UUID | None, actor: str) -> None:
        """
        Remove a user account permanently, refusing self-deletion.

        :param user_id: target user UUID.
        :param acting_user_id: acting admin's user UUID, if session-backed.
        :param actor: audit actor label.
        """
        await self._user_mgmt.delete_user(user_id, acting_user_id=acting_user_id, actor=actor)

    async def close_session(self, token: str) -> None:
        """
        End one browser session.

        :param token: the session cookie value.
        """
        await self._sessions.end(hash_token(token))

    async def list_users(self) -> list[IdentityUser]:
        """
        Return every user, oldest first.

        :return: Every user, oldest first.
        """
        return await self._users.all()

    async def resolve_role_id(self, ref: str) -> UUID | None:
        """
        Resolve a custom RBAC role UUID from its UUID string or case-insensitive name.

        :param ref: role UUID string or exact role name.
        :return: A custom RBAC role UUID from its UUID string or case-insensitive name.
        """
        role = await self._users.find_role_by_ref(ref)
        return role.id if role is not None else None

    async def set_user(self, user_id: UUID, *, platform_admin: bool, disabled: bool, actor: str) -> None:
        """
        Change a user's authority, end their sessions and audit the change.

        :param user_id: the user to change.
        :param platform_admin: whether the user has platform authority afterwards.
        :param disabled: whether the user is blocked afterwards.
        :param actor: the audit label of whoever makes the change.
        """
        await self._user_mgmt.set_user(user_id, platform_admin=platform_admin, disabled=disabled, actor=actor)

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
        await self._user_mgmt.set_member(user_id, project_id, assignment, actor=actor)

    async def _require_login_capacity(self) -> None:
        """
        Refuse a new sign-in when too many are pending.

        :raises LoginCapacityError: if the limit is reached.
        """
        if await self._sessions.count_logins() >= MAX_PENDING_LOGINS:
            raise LoginCapacityError("too many pending sign-ins")


def _require_enabled(user: IdentityUser) -> None:
    """
    Refuse a disabled user.

    :param user: the user.
    :raises UserDisabledError: if an administrator disabled them.
    """
    if user.disabled:
        raise UserDisabledError(f"user {user.id} is disabled")
