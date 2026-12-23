"""
Additive wire models for KMS libvirt volume secrets and LUKS/qcow2 disk encryption.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["DiskEncryptionSpec", "LibvirtSecretResult", "LibvirtSecretSyncSpec"]


class _KmsMessage(BaseModel):
    """
    Base for KMS and disk encryption contracts: frozen and strict on extra fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class LibvirtSecretSyncSpec(_KmsMessage):
    """
    Payload pushing a KMS-wrapped passphrase into a host libvirt secret object.
    """

    secret_uuid: UUID
    description: str = Field(min_length=1, max_length=256)
    usage_name: str = Field(min_length=1, max_length=256)
    secret_base64: str = Field(min_length=16, max_length=512)


class LibvirtSecretResult(_KmsMessage):
    """
    Confirmation returned by a host agent after defining and populating a libvirt secret.
    """

    secret_uuid: UUID
    usage_name: str
    defined: bool


class DiskEncryptionSpec(_KmsMessage):
    """
    Typed LUKS/qcow2 encryption descriptor bound to a libvirt volume secret.
    """

    format: Literal["qcow", "luks", "luks2"] = "luks"
    secret_uuid: UUID
    cipher_name: str = "aes"
    cipher_size: int = Field(default=256, ge=128, le=512)
