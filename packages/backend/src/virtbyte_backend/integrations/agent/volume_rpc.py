"""
Libvirt storage pool volume upload, download, clone, and resize RPC methods for ``AgentClient``.
"""

from collections.abc import AsyncIterator
from uuid import UUID

import httpx

from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.integrations.agent.base import (
    IMAGE_UPLOAD_TIMEOUT,
    AgentAddress,
    AgentClientBase,
    RpcRequest,
    RpcResponse,
)
from virtbyte_backend.integrations.agent.transport import AgentError, error_summary
from virtbyte_contracts.agent import STORAGE_POOLS_PATH
from virtbyte_contracts.storage import (
    AgentOvaImportResult,
    PoolUrlPullSpec,
    VolumeCloneSpec,
    VolumeEntry,
    VolumeResizeSpec,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["VolumeAgentMixin"]


class VolumeAgentMixin(AgentClientBase):
    """
    Agent calls for streaming pool volume uploads/downloads, libvirt clones, and resizes.
    """

    async def upload_pool_volume_content(
        self,
        address: AgentAddress,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Stream uploaded bytes (and optional qcow2 validation) straight into a libvirt pool volume.

        :param address: agent origin and certificate pin.
        :param spec: destination, declared length and upload validation options.
        :param chunks: incoming async byte iterator.
        :raises AgentError: on transport, validation, or libvirt refusal.
        """
        client = await self._client(address.endpoint, address.pin, traffic="bulk")
        url = f"{address.endpoint.rstrip('/')}{STORAGE_POOLS_PATH}/{spec.pool_uuid}/volumes/{spec.volume_name}/content"
        params: dict[str, str] = {"fmt": spec.fmt, "validate_image": "true" if spec.validate_image else "false"}
        if spec.expected_sha256 is not None:
            params["sha256"] = spec.expected_sha256

        try:
            response = await client.put(
                url,
                params=params,
                content=chunks,
                headers={"content-length": str(spec.declared_length), "content-type": "application/octet-stream"},
                timeout=self._timeouts(IMAGE_UPLOAD_TIMEOUT),
            )
            response.raise_for_status()
            return VolumeUploadResult.model_validate_json(response.content)
        except httpx.HTTPError as error:
            raise AgentError(f"pool volume upload failed: {error_summary(error)}") from error
        except ValueError as error:
            raise AgentError("pool volume upload returned an invalid response") from error

    async def open_pool_volume_stream(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, volume_name: str
    ) -> AsyncIterator[bytes]:
        """
        Open a streaming download of a libvirt storage pool volume over mTLS.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume filename.
        """
        path = f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/{volume_name}/content"
        return await self._open_stream(endpoint, pin, path, error_prefix="pool volume download failed")

    async def clone_pool_volume(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: VolumeCloneSpec
    ) -> VolumeEntry:
        """
        Clone an existing volume inside or across libvirt pools on the same host agent.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: target libvirt pool UUID.
        :param spec: source pool/volume and target volume name.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest(
                "POST",
                f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/clone",
                body=spec.model_dump_json(),
                request_timeout=IMAGE_UPLOAD_TIMEOUT,
            ),
            RpcResponse(VolumeEntry, "cloned volume result"),
        )

    async def resize_pool_volume(
        self, address: AgentAddress, *, pool_uuid: UUID, volume_name: str, spec: VolumeResizeSpec
    ) -> VolumeEntry:
        """
        Resize an existing libvirt pool volume on a host agent.

        :param address: agent origin and certificate pin.
        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume filename.
        :param spec: new target capacity in bytes.
        """
        return await self._request_model(
            address,
            RpcRequest("PATCH", f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/{volume_name}", body=spec.model_dump_json()),
            RpcResponse(VolumeEntry, "resized volume result"),
        )

    async def pull_pool_volume_from_url(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, spec: PoolUrlPullSpec
    ) -> VolumeUploadResult:
        """
        Instruct a host agent to pull a remote HTTP(S) image or ISO straight into ``pool_uuid``.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param pool_uuid: target libvirt pool UUID.
        :param spec: source URL, volume name, media kind and optional digest/byte bounds.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest(
                "POST",
                f"{STORAGE_POOLS_PATH}/{pool_uuid}/volumes/pull",
                body=spec.model_dump_json(),
                request_timeout=IMAGE_UPLOAD_TIMEOUT,
            ),
            RpcResponse(VolumeUploadResult, "pulled volume result"),
        )

    async def import_ova_to_pool(
        self,
        address: AgentAddress,
        *,
        pool_uuid: UUID,
        stream: UploadStream[int],
        volume_name: str | None = None,
    ) -> AgentOvaImportResult:
        """
        Stream an ``.ova`` archive directly to the host agent for extraction and pool ingestion.

        :param address: agent origin and certificate pin.
        :param pool_uuid: target libvirt pool UUID.
        :param stream: incoming OVA stream and declared length.
        :param volume_name: optional target qcow2 volume filename inside ``pool_uuid``.
        :raises AgentError: on transport, OVF/manifest validation, or libvirt refusal.
        """
        client = await self._client(address.endpoint, address.pin, traffic="bulk")
        url = f"{address.endpoint.rstrip('/')}{STORAGE_POOLS_PATH}/{pool_uuid}/ova/import"
        params = {"volume_name": volume_name} if volume_name is not None else {}
        try:
            response = await client.post(
                url,
                params=params,
                content=stream.chunks,
                headers={"content-length": str(stream.declared_bytes), "content-type": "application/octet-stream"},
                timeout=self._timeouts(IMAGE_UPLOAD_TIMEOUT),
            )
            response.raise_for_status()
            return AgentOvaImportResult.model_validate_json(response.content)
        except httpx.HTTPError as error:
            raise AgentError(f"pool OVA import failed: {error_summary(error)}") from error
        except ValueError as error:
            raise AgentError("pool OVA import returned an invalid response") from error
