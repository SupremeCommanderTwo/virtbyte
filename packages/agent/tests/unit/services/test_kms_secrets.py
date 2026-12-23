"""
Agent unit tests for KMS libvirt Secret RPC lifecycle and typed StorageEncryption XML models.
"""

import base64
from uuid import UUID, uuid4

from virtbyte_agent.services.kms import HostSecretService, build_disk_encryption_model, build_secret_model
from virtbyte_contracts.kms import DiskEncryptionSpec, LibvirtSecretSyncSpec


class _FakeSecretClient:
    def __init__(self) -> None:
        self.defined: list[object] = []
        self.values: dict[UUID, bytes] = {}
        self.undefined: list[UUID] = []

    async def define_secret(self, secret: object) -> object:
        self.defined.append(secret)
        return secret

    async def set_secret_value(self, secret: UUID, value: bytes) -> None:
        self.values[secret] = value

    async def undefine_secret(self, secret: UUID) -> None:
        self.undefined.append(secret)


async def test_kms_secret_and_storage_encryption_xml_models() -> None:
    """
    Verify ``HostSecretService`` defines typed libvirt secrets, sets raw DEK bytes, and emits LUKS encryption XML.
    """
    secret_uuid = uuid4()
    dek_b64 = base64.b64encode(b"k" * 32).decode("ascii")
    spec = LibvirtSecretSyncSpec(
        secret_uuid=secret_uuid,
        description="Prod LUKS key",
        usage_name="kms:prod-alias",
        secret_base64=dek_b64,
    )

    secret_xml_model = build_secret_model(spec)
    raw = secret_xml_model.to_xml()
    xml_text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    assert 'private="yes"' in xml_text
    assert 'type="volume"' in xml_text
    assert "kms:prod-alias" in xml_text

    enc_model = build_disk_encryption_model(DiskEncryptionSpec(format="luks", secret_uuid=secret_uuid))
    assert enc_model.format == "luks" and enc_model.cipher is not None and enc_model.cipher.size == 256
    assert enc_model.secrets[0].uuid == str(secret_uuid)

    fake_client = _FakeSecretClient()
    svc = HostSecretService(fake_client)  # type: ignore[arg-type]
    res = await svc.apply_secret(spec)
    assert res.defined is True and res.secret_uuid == secret_uuid
    assert fake_client.values[secret_uuid] == b"k" * 32

    await svc.remove_secret(secret_uuid)
    assert fake_client.undefined == [secret_uuid]
