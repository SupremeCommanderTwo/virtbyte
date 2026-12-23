"""
Host maintenance evacuation and patch orchestration endpoints (``CAPABILITY_HOST_LIFECYCLE``).
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from virtbyte_agent.dependencies import require_host_lifecycle
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_contracts.agent import HOST_EVACUATE_PATH, HOST_FENCE_PATH, HOST_MIGRATION_PREPARE_PATH, HOST_PATCH_PATH
from virtbyte_contracts.host_lifecycle import (
    HostEvacuateRequest,
    HostEvacuateResult,
    HostPatchApplySpec,
    HostPatchInfo,
    HostPatchResult,
)
from virtbyte_contracts.resilience import (
    HostFenceRequest,
    HostFenceResult,
    MigrationPrepareResult,
    MigrationPrepareSpec,
)

__all__ = ["router"]

router = APIRouter()


@router.post(HOST_EVACUATE_PATH, response_model=HostEvacuateResult)
async def evacuate_host(
    body: HostEvacuateRequest,
    lifecycle: Annotated[HostLifecycleService, Depends(require_host_lifecycle)],
) -> HostEvacuateResult:
    """
    Drain running guests on this host before entering maintenance.

    :param body: evacuation options.
    :param lifecycle: host lifecycle manager.
    """
    return await lifecycle.evacuate(body)


@router.get(HOST_PATCH_PATH, response_model=HostPatchInfo)
async def get_host_patches(
    lifecycle: Annotated[HostLifecycleService, Depends(require_host_lifecycle)],
) -> HostPatchInfo:
    """
    Read host kernel and hypervisor versions.

    :param lifecycle: host lifecycle manager.
    :return: Host kernel and hypervisor versions.
    """
    return await lifecycle.patch_info()


@router.post(HOST_PATCH_PATH, response_model=HostPatchResult)
async def apply_host_patches(
    body: HostPatchApplySpec,
    lifecycle: Annotated[HostLifecycleService, Depends(require_host_lifecycle)],
) -> HostPatchResult:
    """
    Verify drainage and orchestrate host patch lifecycle transitions.

    :param body: patch stage transition request.
    :param lifecycle: host lifecycle manager.
    """
    return await lifecycle.apply_patches(body)


@router.post(HOST_MIGRATION_PREPARE_PATH, response_model=MigrationPrepareResult)
async def prepare_host_migration(
    body: MigrationPrepareSpec,
    lifecycle: Annotated[HostLifecycleService, Depends(require_host_lifecycle)],
) -> MigrationPrepareResult:
    """
    Validate destination readiness (pools, URI, CPU capabilities) for live migration.

    :param body: migration preparation spec.
    :param lifecycle: host lifecycle manager.
    """
    return await lifecycle.prepare_migration(body)


@router.post(HOST_FENCE_PATH, response_model=HostFenceResult)
async def fence_host(
    body: HostFenceRequest,
    lifecycle: Annotated[HostLifecycleService, Depends(require_host_lifecycle)],
) -> HostFenceResult:
    """
    Fence an unhealthy host by stopping active guests before HA restart.

    :param body: fencing mode and reason.
    :param lifecycle: host lifecycle manager.
    """
    return await lifecycle.fence_host(body)
