"""
Liveness and readiness: the first never touches the database, the second does.
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from virtbyte_backend.dependencies import get_health_service
from virtbyte_backend.services.health import HealthService

__all__ = ["router"]

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """
    Report that the process is serving requests, whatever the database is doing.
    """
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(health: Annotated[HealthService, Depends(get_health_service)]) -> dict[str, str]:
    """
    Report that the database answers and its schema is the one this code needs.

    :param health: checks the database; a failure answers 503 with a short reason.
    """
    await health.require_ready()
    return {"status": "ready"}
