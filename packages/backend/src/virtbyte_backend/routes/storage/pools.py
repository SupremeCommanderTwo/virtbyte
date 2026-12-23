"""
HTTP API for host storage pool management, storage policies, and artifact storage status.
"""

import os
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status

from virtbyte_backend.dependencies import (
    activate_image_store,
    current_principal,
    get_image_store,
    get_settings,
    get_storage_ops_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.integrations.image_tool import is_running_in_container
from virtbyte_backend.routes.storage.volumes import volumes_router
from virtbyte_backend.runtime_settings import is_image_sandbox_ready
from virtbyte_backend.schemas.storage_ops import (
    ConfigureImageStorageRequest,
    CreateStoragePolicyRequest,
    CreateStoragePoolRequest,
    ImageStorageStatusView,
    ManagedStoragePoolView,
    StoragePolicyView,
)
from virtbyte_backend.services.storage_ops import StorageOpsService
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.storage import HostPoolResult

__all__ = ["storage_admin_router"]

storage_admin_router = APIRouter(prefix="/api/v1/storage", tags=["storage"])
storage_admin_router.include_router(volumes_router)


@storage_admin_router.get(
    "/managed-pools",
    response_model=list[ManagedStoragePoolView],
    dependencies=[Depends(platform_admin)],
)
async def list_managed_pools(
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    node_id: UUID | None = None,
) -> list[ManagedStoragePoolView]:
    """
    List managed host storage pools defined through the platform; platform admins only.

    :param storage: storage operations service.
    :param node_id: optional host node filter.
    :return: The list of managed host storage pools defined through the platform; platform admins only.
    """
    return await storage.list_managed_pools(node_id)


@storage_admin_router.post(
    "/pools",
    response_model=ManagedStoragePoolView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_storage_pool(
    body: CreateStoragePoolRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> ManagedStoragePoolView:
    """
    Define and start a libvirt storage pool (dir, NFS, iSCSI or LVM) on a host node.

    :param body: pool parameters and node ID.
    :param storage: storage operations service.
    """
    return await storage.create_pool(body)


@storage_admin_router.post(
    "/pools/{node_id}/{pool_uuid}/refresh",
    response_model=HostPoolResult,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def refresh_storage_pool(
    node_id: UUID,
    pool_uuid: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> HostPoolResult:
    """
    Refresh a host storage pool's capacity and volume inventory.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param storage: storage operations service.
    """
    return await storage.refresh_pool(node_id, pool_uuid)


@storage_admin_router.delete(
    "/pools/{node_id}/{pool_uuid}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_storage_pool(
    node_id: UUID,
    pool_uuid: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    all_nodes: bool = False,
) -> None:
    """
    Stop and undefine a managed storage pool on a host node or across its cluster.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param storage: storage operations service.
    :param all_nodes: undefine all shared cluster bindings when ``True``.
    """
    await storage.delete_pool(node_id, pool_uuid, all_nodes=all_nodes)


@storage_admin_router.post(
    "/clusters/{cluster_id}/pools/reconcile",
    response_model=list[ManagedStoragePoolView],
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def reconcile_cluster_pools(
    cluster_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> list[ManagedStoragePoolView]:
    """
    Mount all cluster-shared NFS pools onto any cluster host nodes missing them.

    :param cluster_id: target cluster UUID.
    :param storage: storage operations service.
    """
    return await storage.reconcile_cluster_pools(cluster_id)


@storage_admin_router.get(
    "/policies",
    response_model=list[StoragePolicyView],
    dependencies=[Depends(current_principal)],
)
async def list_storage_policies(
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> list[StoragePolicyView]:
    """
    List configured storage placement and tuning policies.

    :param storage: storage operations service.
    :return: The list of configured storage placement and tuning policies.
    """
    return await storage.list_policies()


@storage_admin_router.post(
    "/policies",
    response_model=StoragePolicyView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_storage_policy(
    body: CreateStoragePolicyRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> StoragePolicyView:
    """
    Create a storage placement policy defining allowed pool types and IOPS/caching defaults.

    :param body: policy configuration.
    :param storage: storage operations service.
    """
    return await storage.create_policy(body)


@storage_admin_router.delete(
    "/policies/{policy_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_storage_policy(
    policy_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> None:
    """
    Delete a storage policy; platform admins only.

    :param policy_id: storage policy UUID.
    :param storage: storage operations service.
    """
    await storage.delete_policy(policy_id)


@storage_admin_router.get("/image-storage", response_model=ImageStorageStatusView)
async def get_image_storage_status(
    principal: Annotated[Principal, Depends(current_principal)],
    store: Annotated[ImageStore | None, Depends(get_image_store)],
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> ImageStorageStatusView:
    """
    Report libvirt pool availability and optional backend artifact directory status.

    :param principal: authenticated caller.
    :param store: initialized backend image store, if configured.
    :param storage: storage operations service.
    :param settings: backend runtime configuration.
    """
    pools_ready = await storage.pools.has_active_pool()
    return _image_storage_status_view(store, settings, admin=principal.platform_admin, pool_storage_ready=pools_ready)


@storage_admin_router.put(
    "/image-storage",
    response_model=ImageStorageStatusView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def configure_image_storage(
    body: ConfigureImageStorageRequest,
    request: Request,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> ImageStorageStatusView:
    """
    Validate, create, persist, and hot-activate backend ISO and image artifact storage; platform admins only.

    :param body: absolute private directory path for uploaded artifacts.
    :param request: active HTTP request used to update FastAPI app state live.
    :param storage: storage operations service.
    :param settings: backend configuration.
    """
    store = await storage.configure_image_store(body.image_dir)
    await activate_image_store(request, store)
    pools_ready = await storage.pools.has_active_pool()
    return _image_storage_status_view(store, settings, admin=True, pool_storage_ready=pools_ready)


def _image_storage_status_view(
    store: ImageStore | None, settings: BackendSettings, *, admin: bool, pool_storage_ready: bool = False
) -> ImageStorageStatusView:
    """
    Build ``ImageStorageStatusView`` without exposing host paths to non-admin callers.

    :param store: active ``ImageStore`` if configured.
    :param settings: backend settings carrying env overrides and sandbox tool paths.
    :param admin: whether caller may view host filesystem paths.
    :param pool_storage_ready: whether active libvirt storage pools exist for direct pool uploads.
    :return: ``ImageStorageStatusView`` without exposing host paths to non-admin callers.
    """
    sandbox_ok = is_image_sandbox_ready(settings)
    in_container = is_running_in_container()
    source: Literal["env", "database", "unconfigured"] = "unconfigured"
    if store is not None:
        source = "env" if settings.image_dir is not None else "database"

    suggested = _suggested_image_dir()
    return ImageStorageStatusView(
        configured=store is not None,
        source=source,
        sandbox_available=sandbox_ok,
        running_in_container=in_container,
        pool_storage_ready=pool_storage_ready,
        image_dir=str(store.root) if (admin and store is not None) else None,
        default_suggested_dir=suggested if admin else None,
        can_configure_in_ui=admin and settings.image_dir is None,
    )


def _suggested_image_dir() -> str:
    """
    Pick the first candidate directory that already exists writable or whose parent is writable.
    """
    var_lib = Path("/var/lib/virtbyte/images")
    local_share = Path.home() / ".local" / "share" / "virtbyte" / "images"
    tmp_dir = Path(f"/tmp/virtbyte-images-{os.getuid()}")  # noqa: S108

    for candidate in (var_lib, local_share, tmp_dir):
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return str(candidate)

        parent_ok = candidate.parent.is_dir() and os.access(candidate.parent, os.W_OK | os.X_OK)
        if not candidate.exists() and parent_ok:
            return str(candidate)

    return str(tmp_dir)
