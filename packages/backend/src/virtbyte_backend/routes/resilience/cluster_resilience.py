"""
HTTP routes for cluster HA policies, resource pools, affinity rules, and DRS rebalancing.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_engine_wake,
    get_request_id,
    get_resilience_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.resilience import (
    AffinityRuleCreate,
    AffinityRuleView,
    ClusterResiliencePolicyUpdate,
    ClusterResiliencePolicyView,
    DrsEvaluateResult,
    DrsRecommendationView,
    HaFailoverEventView,
    HaFailoverTriggerRequest,
    ResourcePoolCreate,
    ResourcePoolView,
)
from virtbyte_backend.services.resilience import ResilienceService

__all__ = ["cluster_resilience_router"]

cluster_resilience_router = APIRouter(prefix="/api/v1/clusters/{cluster_id}/resilience", tags=["resilience"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@cluster_resilience_router.get("/policy", dependencies=[Depends(current_principal)])
async def get_cluster_resilience_policy(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> ClusterResiliencePolicyView:
    """
    Read cluster HA and DRS settings.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    :return: Cluster HA and DRS settings.
    """
    return await svc.get_policy(cluster_id)


@cluster_resilience_router.put("/policy", dependencies=[Depends(require_csrf)])
async def update_cluster_resilience_policy(
    cluster_id: UUID,
    body: ClusterResiliencePolicyUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ClusterResiliencePolicyView:
    """
    Update cluster HA and DRS policies; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: desired HA and DRS settings.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    """
    return await svc.upsert_policy(cluster_id, body, audit=AuditContext(principal.actor, request_id))


@cluster_resilience_router.get("/resource-pools", dependencies=[Depends(current_principal)])
async def list_resource_pools(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> list[ResourcePoolView]:
    """
    List cluster CPU/memory resource pools.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    :return: The list of cluster CPU/memory resource pools.
    """
    return await svc.list_resource_pools(cluster_id)


@cluster_resilience_router.post(
    "/resource-pools", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)]
)
async def create_resource_pool(
    cluster_id: UUID,
    body: ResourcePoolCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ResourcePoolView:
    """
    Create a cluster CPU/memory resource pool; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: shares, reservations and limits.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    """
    return await svc.create_resource_pool(cluster_id, body, audit=AuditContext(principal.actor, request_id))


@cluster_resilience_router.delete(
    "/resource-pools/{pool_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_resource_pool(
    cluster_id: UUID,
    pool_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> Response:
    """
    Delete a cluster resource pool; platform admins only.

    :param cluster_id: cluster UUID.
    :param pool_id: resource pool UUID.
    :param svc: resilience service.
    """
    await svc.delete_resource_pool(cluster_id, pool_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@cluster_resilience_router.get("/affinity-rules", dependencies=[Depends(current_principal)])
async def list_affinity_rules(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> list[AffinityRuleView]:
    """
    List VM/Host affinity and anti-affinity rules for a cluster.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    :return: The list of vM/Host affinity and anti-affinity rules for a cluster.
    """
    return await svc.list_affinity_rules(cluster_id)


@cluster_resilience_router.post(
    "/affinity-rules", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)]
)
async def create_affinity_rule(
    cluster_id: UUID,
    body: AffinityRuleCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> AffinityRuleView:
    """
    Create a VM/Host placement affinity rule; platform admins only.

    :param cluster_id: cluster UUID.
    :param body: rule definition.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    """
    return await svc.create_affinity_rule(cluster_id, body, audit=AuditContext(principal.actor, request_id))


@cluster_resilience_router.delete(
    "/affinity-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_affinity_rule(
    cluster_id: UUID,
    rule_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> Response:
    """
    Delete an affinity rule; platform admins only.

    :param cluster_id: cluster UUID.
    :param rule_id: rule UUID.
    :param svc: resilience service.
    """
    await svc.delete_affinity_rule(cluster_id, rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@cluster_resilience_router.post("/ha/failover", dependencies=[Depends(require_csrf)])
async def trigger_ha_failover(
    cluster_id: UUID,
    body: HaFailoverTriggerRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> HaFailoverEventView:
    """
    Fence a failed cluster host and restart protected VMs on surviving hosts.

    :param cluster_id: cluster UUID.
    :param body: failed node identifier and dry-run toggle.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    """
    return await svc.trigger_ha_failover(cluster_id, body, audit=AuditContext(principal.actor, request_id))


@cluster_resilience_router.get("/ha/events", dependencies=[Depends(current_principal)])
async def list_ha_events(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> list[HaFailoverEventView]:
    """
    List recorded HA failover events for a cluster.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    :return: The list of recorded HA failover events for a cluster.
    """
    return await svc.list_ha_events(cluster_id)


@cluster_resilience_router.post("/drs/evaluate", dependencies=[Depends(require_csrf), Depends(platform_admin)])
async def evaluate_drs(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> DrsEvaluateResult:
    """
    Evaluate cluster CPU/memory balance and generate DRS rebalance recommendations.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    """
    return await svc.evaluate_drs(cluster_id)


@cluster_resilience_router.get("/drs/recommendations", dependencies=[Depends(current_principal)])
async def list_drs_recommendations(
    cluster_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> list[DrsRecommendationView]:
    """
    List proposed, applied and dismissed DRS rebalance recommendations.

    :param cluster_id: cluster UUID.
    :param svc: resilience service.
    :return: The list of proposed, applied and dismissed DRS rebalance recommendations.
    """
    return await svc.list_drs_recommendations(cluster_id)


@cluster_resilience_router.post("/drs/recommendations/{rec_id}/apply", dependencies=[Depends(require_csrf)])
async def apply_drs_recommendation(
    cluster_id: UUID,
    rec_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> DrsRecommendationView:
    """
    Execute the live migration for a proposed DRS recommendation; platform admins only.

    :param cluster_id: cluster UUID.
    :param rec_id: DRS recommendation UUID.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the durable task engine when migration is queued.
    """
    applied = await svc.apply_drs_recommendation(
        cluster_id, rec_id, context=OperationContext(principal.actor, request_id, key)
    )
    if applied.migration_id is not None:
        wake(
            TaskAccepted(
                task_id=applied.migration_id,
                vm_id=applied.vm_id,
                task_url=f"/api/v1/clusters/{cluster_id}/resilience/drs/recommendations",
                replayed=False,
            )
        )

    return applied


@cluster_resilience_router.post("/drs/apply-all", dependencies=[Depends(require_csrf)])
async def apply_all_drs_recommendations(
    cluster_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> list[DrsRecommendationView]:
    """
    Execute live migrations for all proposed DRS recommendations in ``cluster_id``; platform admins only.

    :param cluster_id: cluster UUID.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes the durable task engine when migrations are queued.
    """
    rows = await svc.apply_all_drs_recommendations(
        cluster_id, context=OperationContext(principal.actor, request_id, key)
    )
    first = next((r for r in rows if r.status == "applied" and r.migration_id is not None), None)
    if first is not None and first.migration_id is not None:
        wake(
            TaskAccepted(
                task_id=first.migration_id,
                vm_id=first.vm_id,
                task_url=f"/api/v1/clusters/{cluster_id}/resilience/drs/recommendations",
                replayed=False,
            )
        )

    return rows


@cluster_resilience_router.post(
    "/drs/recommendations/{rec_id}/dismiss", dependencies=[Depends(require_csrf), Depends(platform_admin)]
)
async def dismiss_drs_recommendation(
    cluster_id: UUID,
    rec_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> DrsRecommendationView:
    """
    Dismiss a DRS rebalance recommendation without migrating.

    :param cluster_id: cluster UUID.
    :param rec_id: DRS recommendation UUID.
    :param svc: resilience service.
    """
    return await svc.dismiss_drs_recommendation(cluster_id, rec_id)
