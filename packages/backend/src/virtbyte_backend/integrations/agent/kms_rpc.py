"""
KMS libvirt secret RPC mixin for ``AgentClient``.
"""

from uuid import UUID

from virtbyte_backend.integrations.agent.base import AgentAddress, AgentClientBase, RpcRequest, RpcResponse
from virtbyte_contracts.agent import HOST_SECRETS_PATH
from virtbyte_contracts.kms import LibvirtSecretResult, LibvirtSecretSyncSpec

__all__ = ["KmsAgentMixin"]


class KmsAgentMixin(AgentClientBase):
    """
    Agent calls for pushing and undefining libvirt volume encryption secrets.
    """

    async def apply_secret(self, endpoint: str, *, pin: bytes, spec: LibvirtSecretSyncSpec) -> LibvirtSecretResult:
        """
        Define and populate a libvirt volume encryption secret on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param spec: secret UUID, usage name, and key material.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", HOST_SECRETS_PATH, body=spec.model_dump_json()),
            RpcResponse(LibvirtSecretResult, "libvirt secret result"),
        )

    async def delete_secret(self, endpoint: str, *, pin: bytes, secret_uuid: UUID) -> None:
        """
        Undefine a libvirt volume encryption secret on a host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param secret_uuid: libvirt secret UUID.
        """
        await self._send(AgentAddress(endpoint, pin), RpcRequest("DELETE", f"{HOST_SECRETS_PATH}/{secret_uuid}"))
