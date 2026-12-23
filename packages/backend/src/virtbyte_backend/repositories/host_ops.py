"""
Host lifecycle audit repository for maintenance patch runs.
"""

from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import HostPatchRun

__all__ = ["HostOpsRepository"]

DEFAULT_LIST_PATCH_RUNS_LIMIT: Final = 50


class HostOpsRepository:
    """
    Queries and writes of ``host_patch_runs``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's database session.
        """
        self._session = session

    async def add_patch_run(self, run: HostPatchRun) -> None:
        """
        Persist a patch inspection or application audit row.

        :param run: the ``HostPatchRun`` row to insert.
        """
        self._session.add(run)
        await self._session.flush()

    async def list_patch_runs(self, node_id: UUID, *, limit: int = DEFAULT_LIST_PATCH_RUNS_LIMIT) -> list[HostPatchRun]:
        """
        Return recent patch runs for a node, newest first.

        :param node_id: the node.
        :param limit: maximum rows to return.
        :return: Recent patch runs for a node, newest first.
        """
        statement = (
            select(HostPatchRun)
            .where(HostPatchRun.node_id == node_id)
            .order_by(HostPatchRun.created_at.desc(), HostPatchRun.id.desc())
            .limit(limit)
        )
        return list((await self._session.scalars(statement)).all())
