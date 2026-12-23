"""
Offsite S3 backup targets, encrypted replication, SSH key vault, and cloud-init snippets.
"""

import base64
import hashlib
import json
from typing import Final
from uuid import UUID

import httpx

from virtbyte_backend.errors import (
    BackupNotFoundError,
    BackupTargetNotFoundError,
    CloudInitSnippetNotFoundError,
    ExtensionConflictError,
    SshKeyNotFoundError,
)
from virtbyte_backend.integrations.s3_backup import (
    BackupEncryption,
    S3BackupError,
    S3Bucket,
    S3Object,
    decrypt_backup_payload,
    encrypt_backup_payload,
    upload_backup_object,
)
from virtbyte_backend.models import BackupTarget, CloudInitSnippet, SshKeyVault
from virtbyte_backend.repositories.extensions import ExtensionsRepository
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
from virtbyte_backend.services.extensions.port import ExtensionsSupport

__all__ = ["_LEGACY_TARGET_KEY_PEPPER", "BackupAndVaultCoordinator"]

_LEGACY_TARGET_KEY_PEPPER: Final[str] = "virtbyte-backup-target-envelope-key-v1"


class BackupAndVaultCoordinator:
    """
    Coordinates offsite S3 backup targets, encrypted replication, SSH key vault, and snippets.
    """

    def __init__(
        self,
        repo: ExtensionsRepository,
        support: ExtensionsSupport,
        *,
        s3_transport: httpx.AsyncBaseTransport | None = None,
        encryption_key: str | None = None,
    ) -> None:
        """
        Initialise the S3 backup and vault coordinator.

        :param repo: extensions repository.
        :param support: shared project/node/agent guards.
        :param s3_transport: optional HTTPX transport override for offline S3 upload tests.
        :param encryption_key: optional envelope key for stored S3 credentials.
        """
        self._repo = repo
        self._support = support
        self._s3_transport = s3_transport
        self.envelope_key = encryption_key or _LEGACY_TARGET_KEY_PEPPER

    async def list_backup_targets(self, project_id: UUID) -> list[BackupTargetView]:
        """
        List configured S3 backup targets for a project.

        :param project_id: owning project UUID.
        :return: The list of configured S3 backup targets for a project.
        """
        await self._support.require_project(project_id)
        return [BackupTargetView.of(t) for t in await self._repo.list_backup_targets(project_id)]

    async def create_backup_target(self, project_id: UUID, body: BackupTargetCreate) -> BackupTargetView:
        """
        Register a new S3 or S3-compatible offsite backup target with envelope-encrypted secret storage.

        :param project_id: owning project UUID.
        :param body: S3 endpoint, bucket, region, and credentials.
        """
        await self._support.require_project(project_id)
        if await self._repo.find_backup_target_by_name(project_id, body.name) is not None:
            raise ExtensionConflictError(f"backup target '{body.name}' already exists")

        encrypted_secret, _ = encrypt_backup_payload(body.secret_access_key.encode("utf-8"), self.envelope_key)
        target = BackupTarget(
            project_id=project_id,
            name=body.name,
            kind=body.kind,
            endpoint_url=str(body.endpoint_url),
            bucket=body.bucket,
            region=body.region,
            prefix=body.prefix,
            access_key_id=body.access_key_id,
            secret_key_enc=base64.b64encode(encrypted_secret).decode("ascii"),
            encryption_enabled=body.encryption_enabled,
        )
        await self._repo.add_backup_target(target)
        return BackupTargetView.of(target)

    async def delete_backup_target(self, project_id: UUID, target_id: UUID) -> None:
        """
        Delete an offsite S3 backup target configuration.

        :param project_id: owning project UUID.
        :param target_id: backup target UUID.
        """
        target = await self._repo.get_backup_target(project_id, target_id)
        if target is None:
            raise BackupTargetNotFoundError(str(target_id))

        await self._repo.delete_backup_target(target)

    async def replicate_backup_to_s3(
        self,
        project_id: UUID,
        vm_id: UUID,
        backup_id: UUID,
        body: BackupReplicateRequest,
    ) -> BackupReplicationResult:
        """
        Encrypt and replicate a VM backup manifest bundle to an offsite S3 target with AWS SigV4.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param backup_id: READY backup UUID.
        :param body: target selection and optional encryption passphrase.
        """
        backup = await self._repo.get_vm_backup(project_id, vm_id, backup_id)
        if backup is None:
            raise BackupNotFoundError(str(backup_id))

        if backup.state != "READY":
            raise ExtensionConflictError(f"backup {backup.name} must be READY to replicate (state={backup.state})")

        target = await self._repo.get_backup_target(project_id, body.target_id)
        if target is None:
            raise BackupTargetNotFoundError(str(body.target_id))

        try:
            secret_bytes = self.decrypt_target_secret(base64.b64decode(target.secret_key_enc))
            secret_key = secret_bytes.decode("utf-8")
        except (S3BackupError, ValueError) as error:
            raise ExtensionConflictError(str(error)) from error

        prefix = target.prefix.strip("/")
        if target.encryption_enabled:
            object_key = f"{prefix}/{vm_id}/{backup.id}.json.enc"
        else:
            object_key = f"{prefix}/{vm_id}/{backup.id}.json"

        object_key = object_key.lstrip("/")

        manifest = json.dumps(
            {
                "backup_id": str(backup.id),
                "project_id": str(project_id),
                "vm_id": str(vm_id),
                "name": backup.name,
                "size_bytes": backup.size_bytes,
                "checksums": backup.checksums,
                "disks": backup.disks,
                "config": backup.config,
            },
            sort_keys=True,
        ).encode("utf-8")

        try:
            result = await upload_backup_object(
                S3Object(
                    S3Bucket(target.endpoint_url, target.bucket, target.region, target.access_key_id, secret_key),
                    object_key,
                ),
                manifest,
                BackupEncryption(target.encryption_enabled, body.encryption_passphrase),
                transport=self._s3_transport,
            )
        except S3BackupError as error:
            raise ExtensionConflictError(str(error)) from error

        backup.replicated_target_id = target.id
        backup.replicated_object_key = result.object_key
        backup.encrypted = result.encrypted
        return BackupReplicationResult(
            backup_id=backup.id,
            target_id=target.id,
            object_key=result.object_key,
            bytes_uploaded=result.bytes_uploaded,
            encrypted=result.encrypted,
            sha256=result.sha256,
            etag=result.etag,
        )

    async def list_ssh_keys(self, project_id: UUID) -> list[SshKeyView]:
        """
        List project SSH public keys stored in the vault.

        :param project_id: owning project UUID.
        :return: The list of project SSH public keys stored in the vault.
        """
        await self._support.require_project(project_id)
        return [SshKeyView.of(entry) for entry in await self._repo.list_ssh_keys(project_id)]

    async def create_ssh_key(self, project_id: UUID, body: SshKeyCreate) -> SshKeyView:
        """
        Store a reusable SSH public key with computed SHA-256 fingerprint.

        :param project_id: owning project UUID.
        :param body: SSH key name and OpenSSH public key string.
        """
        await self._support.require_project(project_id)
        if await self._repo.find_ssh_key_by_name(project_id, body.name) is not None:
            raise ExtensionConflictError(f"SSH key '{body.name}' already exists")

        key_text = body.public_key.strip()
        fingerprint = "SHA256:" + hashlib.sha256(key_text.encode("utf-8")).hexdigest()[:32]
        entry = SshKeyVault(project_id=project_id, name=body.name, public_key=key_text, fingerprint=fingerprint)
        await self._repo.add_ssh_key(entry)
        return SshKeyView.of(entry)

    async def delete_ssh_key(self, project_id: UUID, key_id: UUID) -> None:
        """
        Remove an SSH key from the project vault.

        :param project_id: owning project UUID.
        :param key_id: SSH key UUID.
        """
        entry = await self._repo.get_ssh_key(project_id, key_id)
        if entry is None:
            raise SshKeyNotFoundError(str(key_id))

        await self._repo.delete_ssh_key(entry)

    async def list_cloud_init_snippets(self, project_id: UUID) -> list[CloudInitSnippetView]:
        """
        List reusable cloud-init snippets in a project library.

        :param project_id: owning project UUID.
        :return: The list of reusable cloud-init snippets in a project library.
        """
        await self._support.require_project(project_id)
        return [CloudInitSnippetView.of(s) for s in await self._repo.list_cloud_init_snippets(project_id)]

    async def create_cloud_init_snippet(self, project_id: UUID, body: CloudInitSnippetCreate) -> CloudInitSnippetView:
        """
        Save a reusable cloud-init snippet template in the project library.

        :param project_id: owning project UUID.
        :param body: snippet metadata, packages, and YAML user-data.
        """
        await self._support.require_project(project_id)
        if await self._repo.find_cloud_init_snippet_by_name(project_id, body.name) is not None:
            raise ExtensionConflictError(f"cloud-init snippet '{body.name}' already exists")

        snippet = CloudInitSnippet(
            project_id=project_id,
            name=body.name,
            description=body.description,
            user_data=body.user_data,
            packages=list(body.packages),
            default_username=body.default_username,
        )
        await self._repo.add_cloud_init_snippet(snippet)
        return CloudInitSnippetView.of(snippet)

    async def delete_cloud_init_snippet(self, project_id: UUID, snippet_id: UUID) -> None:
        """
        Delete a cloud-init snippet template from the project library.

        :param project_id: owning project UUID.
        :param snippet_id: snippet UUID.
        """
        snippet = await self._repo.get_cloud_init_snippet(project_id, snippet_id)
        if snippet is None:
            raise CloudInitSnippetNotFoundError(str(snippet_id))

        await self._repo.delete_cloud_init_snippet(snippet)

    def decrypt_target_secret(self, ciphertext: bytes) -> bytes:
        """
        Decrypt a stored S3 secret using the active envelope key, falling back to legacy key material.

        :param ciphertext: base64-decoded encrypted credential payload.
        """
        try:
            return decrypt_backup_payload(ciphertext, self.envelope_key)
        except S3BackupError:
            if self.envelope_key == _LEGACY_TARGET_KEY_PEPPER:
                raise

            return decrypt_backup_payload(ciphertext, _LEGACY_TARGET_KEY_PEPPER)
