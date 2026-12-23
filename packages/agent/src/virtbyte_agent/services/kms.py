"""
Manage libvirt volume encryption secrets and build typed ``StorageEncryption`` XML models.
"""

import base64
import contextlib
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.xml._shared.storage import StorageCipher, StorageEncryption, StorageSecret
from libvirtpy.xml.secret import Secret, SecretUsage

from virtbyte_contracts.kms import DiskEncryptionSpec, LibvirtSecretResult, LibvirtSecretSyncSpec

__all__ = ["HostSecretService", "build_disk_encryption_model", "build_secret_model"]


class HostSecretService:
    """
    Defines, populates, and removes libvirt secrets on a KVM host for KMS-encrypted disks.
    """

    def __init__(self, client: AsyncLibvirtClient) -> None:
        """
        Bind the host's libvirt RPC client.

        :param client: writable libvirt connection.
        """
        self._client = client

    async def apply_secret(self, spec: LibvirtSecretSyncSpec) -> LibvirtSecretResult:
        """
        Define (or update) a persistent private libvirt secret and load its raw key bytes.

        :param spec: secret UUID, volume usage target, and base64 key material.
        """
        defined = await self._client.define_secret(build_secret_model(spec))
        secret_bytes = base64.b64decode(spec.secret_base64.encode("ascii"))
        await self._client.set_secret_value(spec.secret_uuid, secret_bytes)

        return LibvirtSecretResult(
            secret_uuid=UUID(defined.uuid) if defined.uuid else spec.secret_uuid,
            usage_name=spec.usage_name,
            defined=True,
        )

    async def remove_secret(self, secret_uuid: UUID) -> None:
        """
        Remove a libvirt secret idempotently when keys are retired or purged.

        :param secret_uuid: libvirt secret UUID.
        """
        with contextlib.suppress(LibvirtPyError):
            await self._client.undefine_secret(secret_uuid)


def build_secret_model(spec: LibvirtSecretSyncSpec) -> Secret:
    """
    Construct a typed ``libvirtpy.xml.secret.Secret`` definition from ``spec``.

    :param spec: validated secret sync specification.
    """
    return Secret(
        ephemeral=False,
        private=True,
        uuid=str(spec.secret_uuid),
        description=spec.description,
        usage=SecretUsage(type="volume", volume=spec.usage_name),
    )


def build_disk_encryption_model(spec: DiskEncryptionSpec) -> StorageEncryption:
    """
    Construct a typed ``StorageEncryption`` element referencing ``spec.secret_uuid``.

    :param spec: disk cipher and passphrase secret descriptor.
    """
    return StorageEncryption(
        format=spec.format,
        engine="qemu",
        secrets=[StorageSecret(type="passphrase", uuid=str(spec.secret_uuid))],
        cipher=StorageCipher(name=spec.cipher_name, size=spec.cipher_size, mode="xts", hash="sha256"),
    )
