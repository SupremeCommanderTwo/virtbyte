"""
HTTP routes for Datastore Clusters and SDRS evaluation/apply.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_datastore_cluster_service,
    get_engine_wake,
    get_request_id,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.storage_clusters import (
    DatastoreClusterCreate,
    DatastoreClusterView,
    DatastoreMemberUpsert,
    SdrsEvaluateResult,
    SdrsRecommendationView,
    StorageAffinityRuleCreate,
    StorageAffinityRuleView,
)
from virtbyte_backend.services.storage_ops import DatastoreClusterService

__all__ = ["datastore_clusters_router"]

datastore_clusters_router = APIRouter(prefix="/api/v1/storage", tags=["storage"])


@datastore_clusters_router.get(
    "/datastore-clusters",
    response_model=list[DatastoreClusterView],
    dependencies=[Depends(current_principal)],
)
async def list_datastore_clusters(
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> list[DatastoreClusterView]:
    """
    List all logical datastore clusters with member pool utilization and SDRS metadata.

    :param clusters: datastore cluster service.
    :return: All logical datastore clusters with member pool utilization and SDRS metadata.
    """
    return await clusters.list_clusters()


@datastore_clusters_router.post(
    "/datastore-clusters",
    response_model=DatastoreClusterView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_datastore_cluster(
    body: DatastoreClusterCreate,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> DatastoreClusterView:
    """
    Create a logical datastore cluster with SDRS thresholds; platform admins only.

    :param body: cluster definition and SDRS thresholds.
    :param clusters: datastore cluster service.
    """
    return await clusters.create_cluster(body)


@datastore_clusters_router.delete(
    "/datastore-clusters/{dc_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_datastore_cluster(
    dc_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> None:
    """
    Delete a datastore cluster and its memberships/rules; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param clusters: datastore cluster service.
    """
    await clusters.delete_cluster(dc_id)


@datastore_clusters_router.put(
    "/datastore-clusters/{dc_id}/members",
    response_model=DatastoreClusterView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def upsert_datastore_cluster_member(
    dc_id: UUID,
    body: DatastoreMemberUpsert,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> DatastoreClusterView:
    """
    Add a storage pool to ``dc_id`` or update its maintenance mode/weight; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param body: storage pool ID and maintenance flags.
    :param clusters: datastore cluster service.
    """
    return await clusters.upsert_member(dc_id, body)


@datastore_clusters_router.delete(
    "/datastore-clusters/{dc_id}/members/{pool_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def remove_datastore_cluster_member(
    dc_id: UUID,
    pool_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> None:
    """
    Detach ``pool_id`` from datastore cluster ``dc_id``; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param pool_id: storage pool UUID.
    :param clusters: datastore cluster service.
    """
    await clusters.remove_member(dc_id, pool_id)


@datastore_clusters_router.post(
    "/datastore-clusters/{dc_id}/affinity-rules",
    response_model=StorageAffinityRuleView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_storage_affinity_rule(
    dc_id: UUID,
    body: StorageAffinityRuleCreate,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> StorageAffinityRuleView:
    """
    Create a storage VMDK or VM anti-affinity rule inside ``dc_id``; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param body: anti-affinity rule specification.
    :param clusters: datastore cluster service.
    """
    return await clusters.create_affinity_rule(dc_id, body)


@datastore_clusters_router.delete(
    "/datastore-clusters/{dc_id}/affinity-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_storage_affinity_rule(
    dc_id: UUID,
    rule_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> None:
    """
    Remove a storage affinity rule from ``dc_id``; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param rule_id: affinity rule UUID.
    :param clusters: datastore cluster service.
    """
    await clusters.delete_affinity_rule(dc_id, rule_id)


@datastore_clusters_router.post(
    "/datastore-clusters/{dc_id}/sdrs/evaluate",
    response_model=SdrsEvaluateResult,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def evaluate_sdrs(
    dc_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> SdrsEvaluateResult:
    """
    Evaluate SDRS space balance, maintenance evacuation, and anti-affinity rules; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param clusters: datastore cluster service.
    """
    return await clusters.evaluate_sdrs(dc_id)


@datastore_clusters_router.get(
    "/datastore-clusters/{dc_id}/sdrs/recommendations",
    response_model=list[SdrsRecommendationView],
    dependencies=[Depends(current_principal)],
)
async def list_sdrs_recommendations(
    dc_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> list[SdrsRecommendationView]:
    """
    List recorded SDRS relocation recommendations for ``dc_id``.

    :param dc_id: datastore cluster UUID.
    :param clusters: datastore cluster service.
    :return: The list of recorded SDRS relocation recommendations for ``dc_id``.
    """
    return await clusters.list_recommendations(dc_id)


@datastore_clusters_router.post(
    "/datastore-clusters/{dc_id}/sdrs/recommendations/{rec_id}/apply",
    response_model=SdrsRecommendationView,
    dependencies=[Depends(require_csrf)],
)
async def apply_sdrs_recommendation(
    dc_id: UUID,
    rec_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> SdrsRecommendationView:
    """
    Apply a pending SDRS recommendation by queuing the corresponding disk move; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param rec_id: recommendation UUID.
    :param principal: acting platform admin.
    :param clusters: datastore cluster service.
    :param request_id: HTTP request correlation ID.
    :param wake: wakes task engine.
    """
    applied = await clusters.apply_recommendation(dc_id, rec_id, audit=AuditContext(principal.actor, request_id))
    if applied.task_id is not None:
        wake(
            TaskAccepted(
                task_id=applied.task_id,
                vm_id=applied.vm_id,
                task_url=f"/api/v1/projects/{applied.vm_id}/tasks/{applied.task_id}",
                replayed=False,
            )
        )

    return applied


@datastore_clusters_router.post(
    "/datastore-clusters/{dc_id}/sdrs/apply-all",
    response_model=list[SdrsRecommendationView],
    dependencies=[Depends(require_csrf)],
)
async def apply_all_sdrs_recommendations(
    dc_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> list[SdrsRecommendationView]:
    """
    Apply all pending SDRS recommendations for ``dc_id``; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param principal: acting platform admin.
    :param clusters: datastore cluster service.
    :param request_id: HTTP request correlation ID.
    :param wake: wakes task engine when disk move tasks are queued.
    """
    rows = await clusters.apply_all_recommendations(dc_id, audit=AuditContext(principal.actor, request_id))
    first = next((r for r in rows if r.status == "APPLIED" and r.task_id is not None), None)
    if first is not None and first.task_id is not None:
        wake(
            TaskAccepted(
                task_id=first.task_id,
                vm_id=first.vm_id,
                task_url=f"/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations",
                replayed=False,
            )
        )

    return rows


@datastore_clusters_router.post(
    "/datastore-clusters/{dc_id}/sdrs/recommendations/{rec_id}/dismiss",
    response_model=SdrsRecommendationView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def dismiss_sdrs_recommendation(
    dc_id: UUID,
    rec_id: UUID,
    clusters: Annotated[DatastoreClusterService, Depends(get_datastore_cluster_service)],
) -> SdrsRecommendationView:
    """
    Dismiss a pending SDRS recommendation; platform admins only.

    :param dc_id: datastore cluster UUID.
    :param rec_id: recommendation UUID.
    :param clusters: datastore cluster service.
    """
    return await clusters.dismiss_recommendation(dc_id, rec_id)
