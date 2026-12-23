"""
The request's database session, and waking the task engine after the response.
"""

from collections.abc import AsyncIterator, Callable
from typing import Annotated

from fastapi import BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies.state import get_database, get_task_engine
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.workers.tasks import TaskEngine

__all__ = ["get_db_session", "get_engine_wake"]


def get_engine_wake(
    background_tasks: BackgroundTasks, engine: Annotated[TaskEngine | None, Depends(get_task_engine)]
) -> Callable[[TaskAccepted], None]:
    """
    Return a function that wakes the task engine for a new task once the response is sent.

    The request's transaction commits before the response, so the engine always
    finds the task the request created.

    :param background_tasks: the request's after-response work.
    :param engine: the task engine, if the backend can call agents.
    :return: A function that wakes the task engine for a new task once the response is sent.
    """

    def wake(accepted: TaskAccepted) -> None:
        """
        Schedule the wake-up, unless the request replayed an earlier one.

        :param accepted: the task the request created or replayed.
        """
        if engine is not None and not accepted.replayed:
            background_tasks.add_task(engine.wake)

    return wake


async def get_db_session(database: Annotated[Database, Depends(get_database)]) -> AsyncIterator[AsyncSession]:
    """
    Open the request's database session; commit it if the endpoint succeeds, roll it back if it raises.

    :param database: the database engine.
    :yields: The active database session.
    """
    async with database.session() as session:
        yield session
        await session.commit()
