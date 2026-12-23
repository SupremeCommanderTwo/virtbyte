"""
HTTP API routes for KMS encryption keys, libvirt host secret distribution, and multi-site federation.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_kms_federation_service,
    get_project_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.kms_federation import (
    DiskEncryptionBindingView,
    DiskEncryptionBindRequest,
    FederationHeartbeatRequest,
    FederationQuorumSummaryView,
    FederationSiteCreate,
    FederationSiteUpdate,
    FederationSiteView,
    KmsKeyCreate,
    KmsKeyView,
    KmsSecretPushResult,
)
from virtbyte_backend.services.kms_federation import KmsFederationService
from virtbyte_backend.services.projects import ProjectService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/enterprise", tags=["kms-federation"])


@router.get("/kms/keys", response_model=list[KmsKeyView])
async def list_kms_keys(
    principal: Annotated[Principal, Depends(current_principal)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    project_id: UUID | None = None,
) -> list[KmsKeyView]:
    """
    List global KMS keys or project-visible KMS keys.

    :param principal: authenticated caller.
    :param kms: KMS & federation service.
    :param projects: project RBAC helper.
    :param project_id: optional project UUID filter (required if caller is not platform admin).
    :return: The list of global KMS keys or project-visible KMS keys.
    """
    if not principal.platform_admin:
        if project_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "platform admin or project_id filter required")

        await projects.require_permission(principal, project_id, Permission.VIEW)

    return await kms.list_keys(project_id=project_id)


@router.post(
    "/kms/keys", response_model=KmsKeyView, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)]
)
async def create_kms_key(
    body: KmsKeyCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> KmsKeyView:
    """
    Create and envelope-wrap a 256-bit KMS disk encryption key; platform admins only.

    :param body: KMS key specification.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.create_key(body, actor=principal.actor)


@router.post("/kms/keys/{key_id}/rotate", response_model=KmsKeyView, dependencies=[Depends(require_csrf)])
async def rotate_kms_key(
    key_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> KmsKeyView:
    """
    Rotate DEK key material while retaining its libvirt secret UUID; platform admins only.

    :param key_id: KMS key UUID.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.rotate_key(key_id, actor=principal.actor)


@router.delete("/kms/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_kms_key(
    key_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> None:
    """
    Delete an unbound KMS key and undefine its libvirt secret across active hosts; platform admins only.

    :param key_id: KMS key UUID.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    await kms.delete_key(key_id, actor=principal.actor)


@router.post("/kms/keys/{key_id}/push-hosts", response_model=KmsSecretPushResult, dependencies=[Depends(require_csrf)])
async def push_kms_key_to_hosts(
    key_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> KmsSecretPushResult:
    """
    Unwrap KMS DEK and push the volume secret over mTLS into libvirt on capable hosts; platform admins only.

    :param key_id: KMS key UUID.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.push_key_to_hosts(key_id, actor=principal.actor)


@router.get("/kms/bindings", response_model=list[DiskEncryptionBindingView])
async def list_disk_encryption_bindings(
    principal: Annotated[Principal, Depends(current_principal)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    project_id: UUID | None = None,
) -> list[DiskEncryptionBindingView]:
    """
    List disk-to-KMS encryption bindings globally or for ``project_id``.

    :param principal: authenticated caller.
    :param kms: KMS & federation service.
    :param projects: project RBAC helper.
    :param project_id: optional project UUID filter.
    :return: The list of disk-to-KMS encryption bindings globally or for ``project_id``.
    """
    if not principal.platform_admin:
        if project_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "platform admin or project_id filter required")

        await projects.require_permission(principal, project_id, Permission.VIEW)

    return await kms.list_disk_bindings(project_id=project_id)


@router.post(
    "/kms/disks/{disk_id}/bind", response_model=DiskEncryptionBindingView, dependencies=[Depends(require_csrf)]
)
async def bind_disk_encryption(
    disk_id: UUID,
    body: DiskEncryptionBindRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> DiskEncryptionBindingView:
    """
    Associate a virtual disk with a KMS key and sync libvirt volume secrets across hosts; platform admins only.

    :param disk_id: virtual disk UUID.
    :param body: key binding and LUKS/qcow2 cipher options.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.bind_disk_encryption(disk_id, body, actor=principal.actor)


@router.get("/federation/sites", response_model=list[FederationSiteView], dependencies=[Depends(platform_admin)])
async def list_federation_sites(
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> list[FederationSiteView]:
    """
    List registered peer control-plane sites in federation; platform admins only.

    :param kms: KMS & federation service.
    :return: The list of registered peer control-plane sites in federation; platform admins only.
    """
    return await kms.list_sites()


@router.get("/federation/summary", response_model=FederationQuorumSummaryView, dependencies=[Depends(platform_admin)])
async def get_federation_quorum_summary(
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> FederationQuorumSummaryView:
    """
    Evaluate multi-site federation quorum and total federated cluster/VM counts; platform admins only.

    :param kms: KMS & federation service.
    """
    return await kms.quorum_summary()


@router.post(
    "/federation/sites",
    response_model=FederationSiteView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_federation_site(
    body: FederationSiteCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> FederationSiteView:
    """
    Register a control-plane site or witness in federation; platform admins only.

    :param body: site name, role, region, and endpoint URL.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.create_site(body, actor=principal.actor)


@router.put("/federation/sites/{site_id}", response_model=FederationSiteView, dependencies=[Depends(require_csrf)])
async def update_federation_site(
    site_id: UUID,
    body: FederationSiteUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> FederationSiteView:
    """
    Update federation site role, region, API URL, or state; platform admins only.

    :param site_id: federation site UUID.
    :param body: fields to modify.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.update_site(site_id, body, actor=principal.actor)


@router.delete(
    "/federation/sites/{site_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def delete_federation_site(
    site_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> None:
    """
    Remove a federation site entry; platform admins only.

    :param site_id: federation site UUID.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    await kms.delete_site(site_id, actor=principal.actor)


@router.post(
    "/federation/sites/{site_id}/heartbeat",
    response_model=FederationSiteView,
    dependencies=[Depends(require_csrf)],
)
async def record_federation_heartbeat(
    site_id: UUID,
    body: FederationHeartbeatRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    kms: Annotated[KmsFederationService, Depends(get_kms_federation_service)],
) -> FederationSiteView:
    """
    Record health heartbeat, replication lag, and inventory totals for ``site_id``; platform admins only.

    :param site_id: federation site UUID.
    :param body: heartbeat metrics payload.
    :param principal: acting platform admin.
    :param kms: KMS & federation service.
    """
    return await kms.record_heartbeat(site_id, body, actor=principal.actor)
