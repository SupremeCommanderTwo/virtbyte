"""
Storing and reading enrollment invitations.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import Enrollment

__all__ = ["EnrollmentRepository"]


class EnrollmentRepository:
    """
    Queries and writes of the ``enrollments`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def add(self, enrollment: Enrollment) -> None:
        """
        Insert an invitation and assign its id.

        :param enrollment: the new invitation.
        """
        self._session.add(enrollment)
        await self._session.flush()

    async def count_unused(self, cluster_id: UUID, now: datetime) -> int:
        """
        Count a cluster's invitations that can still be redeemed.

        :param cluster_id: the cluster.
        :param now: the current time.
        """
        statement = (
            select(func.count())
            .select_from(Enrollment)
            .where(
                Enrollment.cluster_id == cluster_id,
                Enrollment.csr_hash.is_(None),
                Enrollment.revoked.is_(False),
                Enrollment.expires_at > now,
            )
        )
        return await self._session.scalar(statement) or 0

    async def page(self, cluster_id: UUID, *, after: UUID | None, limit: int) -> list[Enrollment]:
        """
        Return a page of a cluster's invitations ordered by id.

        :param cluster_id: the cluster.
        :param after: the last id of the previous page, or ``None``.
        :param limit: the page size.
        :return: A page of a cluster's invitations ordered by id.
        """
        statement = select(Enrollment).where(Enrollment.cluster_id == cluster_id).order_by(Enrollment.id).limit(limit)
        if after is not None:
            statement = statement.where(Enrollment.id > after)

        return list((await self._session.scalars(statement)).all())

    async def find(self, cluster_id: UUID, enrollment_id: UUID, *, lock: bool = False) -> Enrollment | None:
        """
        Return an invitation of a cluster, or ``None``.

        :param cluster_id: the cluster it must belong to.
        :param enrollment_id: the invitation.
        :param lock: whether to hold a row lock until the transaction ends.
        :return: An invitation of a cluster, or ``None``.
        """
        statement = select(Enrollment).where(Enrollment.id == enrollment_id, Enrollment.cluster_id == cluster_id)
        return await self._session.scalar(statement.with_for_update() if lock else statement)

    async def lock_by_token(self, token_hash: bytes) -> Enrollment | None:
        """
        Return the invitation with this token hash, locked.

        :param token_hash: the hash of the bearer token.
        :return: The invitation with this token hash, locked.
        """
        statement = select(Enrollment).where(Enrollment.token_hash == token_hash).with_for_update()
        return await self._session.scalar(statement)
