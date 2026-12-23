"""
The clusters HTTP API; platform admins only.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import get_cluster_service, get_request_id, platform_admin, require_csrf
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.clusters import ClusterCreate, ClusterPage, ClusterView
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.services.clusters import ClusterService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/clusters", tags=["clusters"])


@router.get("", dependencies=[Depends(platform_admin)])
async def list_clusters(
    page: Annotated[ForwardPageParams, Depends()],
    clusters: Annotated[ClusterService, Depends(get_cluster_service)],
) -> ClusterPage:
    """
    List clusters a page at a time.

    :param page: cursor and requested page size.
    :param clusters: the cluster service.
    :return: A page of clusters ordered by ID.
    """
    return await clusters.list_clusters(page=page)


@router.get("/{cluster_id}", dependencies=[Depends(platform_admin)])
async def get_cluster(
    cluster_id: UUID,
    clusters: Annotated[ClusterService, Depends(get_cluster_service)],
) -> ClusterView:
    """
    Return one cluster.

    :param cluster_id: the cluster.
    :param clusters: the cluster service.
    :return: One cluster.
    """
    return await clusters.get_cluster(cluster_id)


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_cluster(
    body: ClusterCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    clusters: Annotated[ClusterService, Depends(get_cluster_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ClusterView:
    """
    Create a cluster.

    :param body: the new cluster's attributes.
    :param principal: the platform admin creating it.
    :param clusters: the cluster service.
    :param request_id: correlates the audit event with this request.
    """
    return await clusters.create_cluster(body.name.strip(), audit=AuditContext(principal.actor, request_id))
