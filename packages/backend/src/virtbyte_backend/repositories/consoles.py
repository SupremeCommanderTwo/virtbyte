"""
Console sessions: grants, their single redemption, and their end.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.console_access import ConsoleHashes, ConsoleRedemption
from virtbyte_backend.models import ConsoleSession

__all__ = ["ConsoleRepository"]


class ConsoleRepository:
    """
    Queries and writes of the ``console_sessions`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: a short transaction of the console relay, or the request's session.
        """
        self._session = session

    async def add(self, record: ConsoleSession) -> None:
        """
        Insert a grant and assign its id.

        :param record: the new grant.
        """
        self._session.add(record)
        await self._session.flush()

    async def get(self, session_id: UUID) -> ConsoleSession | None:
        """
        Return a console session, or ``None``.

        :param session_id: the session.
        :return: A console session, or ``None``.
        """
        return await self._session.get(ConsoleSession, session_id)

    async def redeem(
        self, project_id: UUID, session_id: UUID, credentials: ConsoleHashes, redemption: ConsoleRedemption
    ) -> ConsoleSession | None:
        """
        Redeem a matching, unused, unexpired console grant atomically.

        :param project_id: project in the URL.
        :param session_id: session in the URL.
        :param credentials: presented actor and hashed ticket/browser secret.
        :param redemption: redeeming worker, timestamp and cross-worker grant policy.
        :return: active session, if one matched.
        """
        where_clauses = [
            ConsoleSession.id == session_id,
            ConsoleSession.project_id == project_id,
            ConsoleSession.state == "GRANTED",
            ConsoleSession.ticket_hash == credentials.ticket_hash,
            ConsoleSession.browser_hash == credentials.browser_hash,
            ConsoleSession.actor == credentials.actor,
            ConsoleSession.connect_before > redemption.now,
            ConsoleSession.expires_at > redemption.now,
        ]
        if not redemption.allow_cross_backend:
            where_clauses.append(ConsoleSession.backend_id == redemption.backend_id)

        statement = (
            update(ConsoleSession)
            .where(*where_clauses)
            .values(state="ACTIVE", redeemed_by_backend_id=redemption.backend_id)
            .returning(ConsoleSession)
        )
        return await self._session.scalar(statement)

    async def close(self, session_id: UUID) -> bool:
        """
        Close a session that is still open.

        :param session_id: the session.
        :return: whether this call closed it.
        """
        statement = (
            update(ConsoleSession)
            .where(ConsoleSession.id == session_id, ConsoleSession.state != "CLOSED")
            .values(state="CLOSED")
        )
        result = await self._session.execute(statement)
        if not isinstance(result, CursorResult):
            raise RuntimeError("console update did not return a cursor result")

        return bool(result.rowcount)

    async def prune(self, expired_before: datetime, limit: int) -> None:
        """
        Delete a batch of sessions that expired long ago.

        :param expired_before: the cutoff.
        :param limit: at most this many.
        """
        old = select(ConsoleSession.id).where(ConsoleSession.expires_at < expired_before).limit(limit)
        await self._session.execute(delete(ConsoleSession).where(ConsoleSession.id.in_(old)))

    async def open_on_node(self, node_id: UUID, now: datetime) -> int:
        """
        Count a node's sessions that are not closed and not expired.

        :param node_id: the node.
        :param now: the current time.
        """
        statement = (
            select(func.count())
            .select_from(ConsoleSession)
            .where(ConsoleSession.node_id == node_id, ConsoleSession.state != "CLOSED", ConsoleSession.expires_at > now)
        )
        return int(await self._session.scalar(statement) or 0)
