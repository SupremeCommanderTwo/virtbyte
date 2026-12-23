"""
Request-scoped operator task recovery.
"""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.dependencies.services.compute_storage import get_admission
from virtbyte_backend.dependencies.session import get_db_session
from virtbyte_backend.dependencies.state import get_clock
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute.operator_tasks import OperatorTaskCoordinator

__all__ = ["get_operator_tasks"]


def get_operator_tasks(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> OperatorTaskCoordinator:
    """
    Build the recovery coordinator.

    :param session: request transaction.
    :param admission: admission checks.
    :param clock: current time.
    :return: The recovery coordinator.
    """
    return OperatorTaskCoordinator(session, admission, clock)
