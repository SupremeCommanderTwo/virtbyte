"""
Request-scoped bulk VM operations.
"""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.dependencies.services.compute_storage import (
    get_compute_service,
    get_management_service,
    get_snapshot_service,
)
from virtbyte_backend.dependencies.services.platform import get_project_service
from virtbyte_backend.dependencies.session import get_db_session
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.snapshots import SnapshotService
from virtbyte_backend.services.vm_dispatch import BulkVmExecutor

__all__ = ["get_bulk_executor"]


def get_bulk_executor(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    compute: Annotated[ComputeService, Depends(get_compute_service)],
    management: Annotated[ManagementService, Depends(get_management_service)],
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
) -> BulkVmExecutor:
    """
    Compose batch admission over a single request transaction.

    :param session: database session.
    :param projects: resource permissions.
    :param compute: power actions.
    :param management: forced stops.
    :param snapshots: snapshot admission.
    """
    return BulkVmExecutor(session, projects, compute, management, snapshots)
