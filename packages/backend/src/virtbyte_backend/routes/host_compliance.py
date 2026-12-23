"""
HTTP API routes for vLCM-style cluster host compliance profiles, drift scans, and rolling remediation.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from virtbyte_backend.dependencies import (
    get_host_compliance_service,
    get_host_lifecycle_service,
    get_node_service,
    get_request_id,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.host_compliance import (
    ClusterComplianceReportView,
    HostComplianceProfileUpdate,
    HostComplianceProfileView,
    HostRemediationRequest,
    HostRemediationRunView,
)
from virtbyte_backend.services.host_compliance import HostComplianceService
from virtbyte_backend.services.host_lifecycle import HostLifecycleService
from virtbyte_backend.services.host_remediation import HostRemediator
from virtbyte_backend.services.nodes import NodeService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/clusters/{cluster_id}/compliance", tags=["host-compliance"])


@router.get("/profile", response_model=HostComplianceProfileView, dependencies=[Depends(platform_admin)])
async def get_compliance_profile(
    cluster_id: UUID,
    compliance: Annotated[HostComplianceService, Depends(get_host_compliance_service)],
) -> HostComplianceProfileView:
    """
    Return the desired host compliance baseline for ``cluster_id``; platform admins only.

    :param cluster_id: cluster UUID.
    :param compliance: host compliance service.
    :return: The desired host compliance baseline for ``cluster_id``; platform admins only.
    """
    return await compliance.get_profile(cluster_id)


@router.put("/profile", response_model=HostComplianceProfileView, dependencies=[Depends(require_csrf)])
async def update_compliance_profile(
    cluster_id: UUID,
    body: HostComplianceProfileUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    compliance: Annotated[HostComplianceService, Depends(get_host_compliance_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> HostComplianceProfileView:
    """
    Create or update the desired host compliance profile for ``cluster_id``; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: desired pool, network, KVM, capability, and patch baseline.
    :param principal: acting platform admin.
    :param compliance: host compliance service.
    :param request_id: HTTP request correlation ID.
    """
    return await compliance.upsert_profile(cluster_id, body, audit=AuditContext(principal.actor, request_id))


@router.post(
    "/scan",
    response_model=ClusterComplianceReportView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def scan_cluster_compliance(
    cluster_id: UUID,
    compliance: Annotated[HostComplianceService, Depends(get_host_compliance_service)],
) -> ClusterComplianceReportView:
    """
    Evaluate all cluster nodes against the baseline profile and report drift; platform admins only.

    :param cluster_id: cluster UUID.
    :param compliance: host compliance service.
    """
    return await compliance.scan_cluster(cluster_id)


@router.get("/remediations", response_model=list[HostRemediationRunView], dependencies=[Depends(platform_admin)])
async def list_remediation_runs(
    cluster_id: UUID,
    compliance: Annotated[HostComplianceService, Depends(get_host_compliance_service)],
) -> list[HostRemediationRunView]:
    """
    List recorded rolling remediation sweeps for ``cluster_id``; platform admins only.

    :param cluster_id: cluster UUID.
    :param compliance: host compliance service.
    :return: The list of recorded rolling remediation sweeps for ``cluster_id``; platform admins only.
    """
    return await compliance.list_remediation_runs(cluster_id)


@router.post("/remediate", response_model=HostRemediationRunView, dependencies=[Depends(require_csrf)])
async def remediate_cluster(
    cluster_id: UUID,
    body: HostRemediationRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    compliance: Annotated[HostComplianceService, Depends(get_host_compliance_service)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> HostRemediationRunView:
    """
    Sequentially evacuate, patch, and restore non-compliant nodes in ``cluster_id``; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: rolling remediation options.
    :param principal: acting platform admin.
    :param compliance: host compliance service.
    :param lifecycle: host lifecycle service.
    :param nodes: node service.
    :param request_id: HTTP request correlation ID.
    """
    return await compliance.remediate_cluster(
        cluster_id, body, audit=AuditContext(principal.actor, request_id), remediator=HostRemediator(lifecycle, nodes)
    )
