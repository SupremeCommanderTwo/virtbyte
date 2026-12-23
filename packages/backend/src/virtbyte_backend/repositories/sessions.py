"""
Pending sign-ins and signed-in browser sessions.
"""

from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import BrowserSession, IdentityUser, OidcLogin

__all__ = ["SessionRepository"]

# Serializes the bounded-admission check across backend replicas.
LOGIN_ADMISSION_LOCK: Final[int] = 729014619


class SessionRepository:
    """
    Queries and writes of ``oidc_logins`` and ``browser_sessions``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def lock_login_admission(self) -> None:
        """
        Hold the admission lock until the transaction ends.
        """
        await self._session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOGIN_ADMISSION_LOCK})

    async def purge_expired_logins(self, now: datetime) -> None:
        """
        Delete sign-ins that were never finished.

        :param now: the current time.
        """
        await self._session.execute(delete(OidcLogin).where(OidcLogin.expires_at <= now))

    async def count_logins(self) -> int:
        """
        Return how many sign-ins are pending.

        :return: How many sign-ins are pending.
        """
        count = await self._session.scalar(select(func.count()).select_from(OidcLogin))
        return count or 0

    def add_login(self, login: OidcLogin) -> None:
        """
        Remember a started sign-in.

        :param login: the sign-in.
        """
        self._session.add(login)

    async def take_login(self, *, state_hash: bytes, browser_hash: bytes, now: datetime) -> OidcLogin | None:
        """
        Delete and return a pending sign-in bound to this browser, if live.

        :param state_hash: the hash of the ``state`` the callback carried.
        :param browser_hash: the hash of the browser's login cookie.
        :param now: the current time.
        """
        statement = (
            delete(OidcLogin)
            .where(
                OidcLogin.state_hash == state_hash, OidcLogin.browser_hash == browser_hash, OidcLogin.expires_at > now
            )
            .returning(OidcLogin)
        )
        return await self._session.scalar(statement)

    def add(self, session: BrowserSession) -> None:
        """
        Start a browser session.

        :param session: the session.
        """
        self._session.add(session)

    async def user_of(self, token_hash: bytes, now: datetime) -> IdentityUser | None:
        """
        Return the enabled user a live session belongs to.

        :param token_hash: the hash of the session cookie.
        :param now: the current time.
        :return: The enabled user a live session belongs to.
        """
        statement = (
            select(IdentityUser)
            .join(BrowserSession, BrowserSession.user_id == IdentityUser.id)
            .where(
                BrowserSession.token_hash == token_hash,
                BrowserSession.expires_at > now,
                IdentityUser.disabled.is_(False),
            )
        )
        return await self._session.scalar(statement)

    async def end(self, token_hash: bytes) -> None:
        """
        End one session.

        :param token_hash: the hash of the session cookie.
        """
        await self._session.execute(delete(BrowserSession).where(BrowserSession.token_hash == token_hash))

    async def end_all_of(self, user_id: UUID) -> None:
        """
        End every session of a user.

        :param user_id: the user.
        """
        await self._session.execute(delete(BrowserSession).where(BrowserSession.user_id == user_id))
