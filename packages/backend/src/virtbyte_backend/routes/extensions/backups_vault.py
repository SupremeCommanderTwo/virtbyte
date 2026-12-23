"""
HTTP routes for offsite S3 backup targets, backup replication, SSH key vault, and cloud-init snippets.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    get_extensions_service,
    platform_admin,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission
from virtbyte_backend.schemas.extensions import (
    BackupReplicateRequest,
    BackupReplicationResult,
    BackupTargetCreate,
    BackupTargetView,
    CloudInitSnippetCreate,
    CloudInitSnippetView,
    SshKeyCreate,
    SshKeyView,
)
from virtbyte_backend.services.extensions import ExtensionsService

__all__ = ["project_extensions_router"]

project_extensions_router = APIRouter()


@project_extensions_router.get(
    "/backup-targets",
    response_model=list[BackupTargetView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_backup_targets(
    project_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> list[BackupTargetView]:
    """
    List offsite S3 backup targets for a project.

    :param project_id: owning project UUID.
    :param svc: extensions service.
    :return: The list of offsite S3 backup targets for a project.
    """
    return await svc.list_backup_targets(project_id)


@project_extensions_router.post(
    "/backup-targets",
    response_model=BackupTargetView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_backup_target(
    project_id: UUID,
    body: BackupTargetCreate,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> BackupTargetView:
    """
    Configure an offsite S3 backup replication target; platform admins only.

    :param project_id: owning project UUID.
    :param body: target S3 bucket and credentials.
    :param svc: extensions service.
    """
    return await svc.create_backup_target(project_id, body)


@project_extensions_router.delete(
    "/backup-targets/{target_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_backup_target(
    project_id: UUID,
    target_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> None:
    """
    Remove an offsite S3 backup target configuration; platform admins only.

    :param project_id: owning project UUID.
    :param target_id: backup target UUID.
    :param svc: extensions service.
    """
    await svc.delete_backup_target(project_id, target_id)


@project_extensions_router.post(
    "/vms/{vm_id}/backups/{backup_id}/replicate",
    response_model=BackupReplicationResult,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def replicate_backup_to_s3(
    project_id: UUID,
    vm_id: UUID,
    backup_id: UUID,
    body: BackupReplicateRequest,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> BackupReplicationResult:
    """
    Encrypt and upload a READY VM backup manifest bundle to an S3 target; platform admins only.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param backup_id: READY backup UUID.
    :param body: replication target and optional encryption passphrase.
    :param svc: extensions service.
    """
    return await svc.replicate_backup_to_s3(project_id, vm_id, backup_id, body)


@project_extensions_router.get(
    "/ssh-keys",
    response_model=list[SshKeyView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_ssh_keys(
    project_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> list[SshKeyView]:
    """
    List reusable SSH public keys stored in the project vault.

    :param project_id: owning project UUID.
    :param svc: extensions service.
    :return: The list of reusable SSH public keys stored in the project vault.
    """
    return await svc.list_ssh_keys(project_id)


@project_extensions_router.post(
    "/ssh-keys",
    response_model=SshKeyView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_ssh_key(
    project_id: UUID,
    body: SshKeyCreate,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> SshKeyView:
    """
    Add a reusable SSH public key to the project vault; platform admins only.

    :param project_id: owning project UUID.
    :param body: SSH key label and OpenSSH public key string.
    :param svc: extensions service.
    """
    return await svc.create_ssh_key(project_id, body)


@project_extensions_router.delete(
    "/ssh-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_ssh_key(
    project_id: UUID,
    key_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> None:
    """
    Remove an SSH public key from the project vault; platform admins only.

    :param project_id: owning project UUID.
    :param key_id: SSH key UUID.
    :param svc: extensions service.
    """
    await svc.delete_ssh_key(project_id, key_id)


@project_extensions_router.get(
    "/cloud-init-snippets",
    response_model=list[CloudInitSnippetView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_cloud_init_snippets(
    project_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> list[CloudInitSnippetView]:
    """
    List reusable cloud-init snippets stored in the project library.

    :param project_id: owning project UUID.
    :param svc: extensions service.
    :return: The list of reusable cloud-init snippets stored in the project library.
    """
    return await svc.list_cloud_init_snippets(project_id)


@project_extensions_router.post(
    "/cloud-init-snippets",
    response_model=CloudInitSnippetView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_cloud_init_snippet(
    project_id: UUID,
    body: CloudInitSnippetCreate,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> CloudInitSnippetView:
    """
    Create a reusable cloud-init snippet in the project library; platform admins only.

    :param project_id: owning project UUID.
    :param body: snippet name, packages, and cloud-init user-data.
    :param svc: extensions service.
    """
    return await svc.create_cloud_init_snippet(project_id, body)


@project_extensions_router.delete(
    "/cloud-init-snippets/{snippet_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_cloud_init_snippet(
    project_id: UUID,
    snippet_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> None:
    """
    Delete a cloud-init snippet from the project library; platform admins only.

    :param project_id: owning project UUID.
    :param snippet_id: snippet UUID.
    :param svc: extensions service.
    """
    await svc.delete_cloud_init_snippet(project_id, snippet_id)
