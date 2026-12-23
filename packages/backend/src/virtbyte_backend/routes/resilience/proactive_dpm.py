"""
HTTP API routes for Proactive HA host health handling and Distributed Power Management (DPM).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from virtbyte_backend.dependencies import (
    current_principal,
    get_host_lifecycle_service,
    get_proactive_dpm_service,
    get_request_id,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.proactive_dpm import (
    DpmEvaluateResult,
    DpmRecommendationView,
    HostPowerStateView,
    ProactiveHealthEventView,
    ProactiveHealthSignalRequest,
)
from virtbyte_backend.services.host_lifecycle import HostLifecycleService
from virtbyte_backend.services.resilience.proactive_dpm import ProactiveDpmService

__all__ = ["proactive_dpm_router"]

proactive_dpm_router = APIRouter(prefix="/api/v1/clusters/{cluster_id}/resilience", tags=["resilience"])


@proactive_dpm_router.get(
    "/proactive-ha/events",
    response_model=list[ProactiveHealthEventView],
    dependencies=[Depends(current_principal)],
)
async def list_proactive_ha_events(
    cluster_id: UUID,
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
) -> list[ProactiveHealthEventView]:
    """
    List recorded Proactive HA host degradation signals and quarantine/evacuation actions.

    :param cluster_id: cluster UUID.
    :param svc: Proactive HA & DPM service.
    :return: The list of recorded Proactive HA host degradation signals and quarantine/evacuation actions.
    """
    return await svc.list_health_events(cluster_id)


@proactive_dpm_router.post(
    "/proactive-ha/signals", response_model=ProactiveHealthEventView, dependencies=[Depends(require_csrf)]
)
async def report_proactive_ha_signal(
    cluster_id: UUID,
    body: ProactiveHealthSignalRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ProactiveHealthEventView:
    """
    Report a host hardware/SMART/memory health signal and run Proactive HA response; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: degradation signal details.
    :param principal: acting platform admin.
    :param svc: Proactive HA & DPM service.
    :param lifecycle: host lifecycle VM drain service.
    :param request_id: HTTP request correlation ID.
    """
    return await svc.report_health_signal(
        cluster_id, body, audit=AuditContext(principal.actor, request_id), lifecycle=lifecycle
    )


@proactive_dpm_router.get(
    "/dpm/hosts",
    response_model=list[HostPowerStateView],
    dependencies=[Depends(current_principal)],
)
async def list_dpm_host_power_states(
    cluster_id: UUID,
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
) -> list[HostPowerStateView]:
    """
    List DPM power states (active vs standby) across cluster hosts.

    :param cluster_id: cluster UUID.
    :param svc: Proactive HA & DPM service.
    :return: The list of dPM power states (active vs standby) across cluster hosts.
    """
    return await svc.list_power_states(cluster_id)


@proactive_dpm_router.get(
    "/dpm/recommendations",
    response_model=list[DpmRecommendationView],
    dependencies=[Depends(current_principal)],
)
async def list_dpm_recommendations(
    cluster_id: UUID,
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
) -> list[DpmRecommendationView]:
    """
    List pending and historical DPM standby/wake recommendations.

    :param cluster_id: cluster UUID.
    :param svc: Proactive HA & DPM service.
    :return: The list of pending and historical DPM standby/wake recommendations.
    """
    return await svc.list_recommendations(cluster_id)


@proactive_dpm_router.post("/dpm/evaluate", response_model=DpmEvaluateResult, dependencies=[Depends(require_csrf)])
async def evaluate_dpm(
    cluster_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DpmEvaluateResult:
    """
    Evaluate cluster utilization against DPM thresholds and emit standby/wake actions; platform admins only.

    :param cluster_id: cluster UUID.
    :param principal: acting platform admin.
    :param svc: Proactive HA & DPM service.
    :param request_id: HTTP request correlation ID.
    """
    return await svc.evaluate_dpm(cluster_id, audit=AuditContext(principal.actor, request_id))


@proactive_dpm_router.post(
    "/dpm/recommendations/{rec_id}/apply",
    response_model=DpmRecommendationView,
    dependencies=[Depends(require_csrf)],
)
async def apply_dpm_recommendation(
    cluster_id: UUID,
    rec_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> DpmRecommendationView:
    """
    Execute a pending DPM recommendation (drain & standby, or wake host); platform admins only.

    :param cluster_id: cluster UUID.
    :param rec_id: DPM recommendation UUID.
    :param principal: acting platform admin.
    :param svc: Proactive HA & DPM service.
    :param lifecycle: host lifecycle service.
    :param request_id: HTTP request correlation ID.
    """
    return await svc.apply_recommendation(
        cluster_id, rec_id, audit=AuditContext(principal.actor, request_id), lifecycle=lifecycle
    )


@proactive_dpm_router.post(
    "/dpm/recommendations/{rec_id}/dismiss",
    response_model=DpmRecommendationView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def dismiss_dpm_recommendation(
    cluster_id: UUID,
    rec_id: UUID,
    svc: Annotated[ProactiveDpmService, Depends(get_proactive_dpm_service)],
) -> DpmRecommendationView:
    """
    Dismiss a pending DPM recommendation without changing host power state; platform admins only.

    :param cluster_id: cluster UUID.
    :param rec_id: DPM recommendation UUID.
    :param svc: Proactive HA & DPM service.
    """
    return await svc.dismiss_recommendation(cluster_id, rec_id)
