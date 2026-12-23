"""
Core mTLS request, JSON validation, streaming, and console-channel mechanics for ``AgentClient``.
"""

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from virtbyte_backend.integrations.agent.connections import OBSERVE_TRAFFIC, AgentConnections, Traffic, TransportOptions
from virtbyte_backend.integrations.agent.transport import (
    AgentError,
    check_stream_status,
    error_summary,
    file_chunks,
    verify_channel,
)
from virtbyte_contracts.agent import COMMANDS_PATH, DOMAIN_OBSERVATIONS_PATH, IMAGES_PATH, OBSERVATION_PATH
from virtbyte_contracts.browser_media import MAX_MEDIA_CHUNK, MEDIA_PATH, MediaGrant
from virtbyte_contracts.commands import CommandRequest, CommandResponse
from virtbyte_contracts.console import CONSOLE_PATH, MAX_FRAME_BYTES, ConsoleGrant

__all__ = [
    "IMAGE_UPLOAD_TIMEOUT",
    "AgentAddress",
    "AgentClientBase",
    "RpcRequest",
    "RpcResponse",
    "TlsIdentity",
    "TransportOptions",
]

MAX_OBSERVATION_BYTES: Final[int] = 4 << 20
MAX_COMMAND_RESPONSE_BYTES: Final[int] = 64 << 10
IMAGE_UPLOAD_TIMEOUT: Final[float] = 600.0

DEFAULT_COMMAND_TIMEOUT: Final = 60.0
DEFAULT_TIMEOUT: Final = 10.0
DEFAULT_TRANSPORT_OPTIONS: Final = TransportOptions()


@dataclass(frozen=True, slots=True)
class AgentAddress:
    """
    Agent origin with its mandatory certificate pin.
    """

    endpoint: str
    pin: bytes


@dataclass(frozen=True, slots=True)
class RpcRequest:
    """
    The HTTP method, path, and optional request data and timeout.
    """

    method: str
    path: str
    body: str | None = None
    params: dict[str, str] | None = None
    request_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class RpcResponse[ModelT]:
    """
    Describe the expected response model and its validation limits.
    """

    model: type[ModelT]
    label: str
    max_bytes: int | None = None
    oversized_message: str | None = None


@dataclass(frozen=True, slots=True)
class TlsIdentity:
    """
    CA and backend certificate/key paths for mutual TLS.
    """

    ca: Path
    cert: Path
    key: Path


class AgentClientBase:
    """
    Calls agents over mutual TLS with pinned leaf certificates.
    """

    def __init__(
        self,
        identity: TlsIdentity,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        command_timeout: float = DEFAULT_COMMAND_TIMEOUT,
        options: TransportOptions = DEFAULT_TRANSPORT_OPTIONS,
    ) -> None:
        """
        Prepare the TLS identity; pooled connections are made per agent.

        :param identity: CA, backend certificate and private key paths.
        :param timeout: seconds to wait for short metadata and observation requests.
        :param command_timeout: seconds to wait for lifecycle command execution requests.
        :param options: Connection pool and timeout configuration.
        """
        self._context = ssl.create_default_context(cafile=str(identity.ca))
        self._context.load_cert_chain(str(identity.cert), str(identity.key))
        self._timeout = timeout
        self._command_timeout = command_timeout
        self._connections = AgentConnections(self._context, options, timeout)

    async def command(self, endpoint: str, *, pin: bytes, request: CommandRequest) -> CommandResponse:
        """
        Send a lifecycle command to an agent.

        :param endpoint: the agent's origin.
        :param pin: the SHA-256 of the certificate the agent must present.
        :param request: the command; resend the identical one to retry it.
        :raises AgentError: if the agent is unreachable, presents another certificate,
            refuses the request or sends an invalid answer. This never proves that
            the command did not run.
        :return: The command outcome and any failure reason.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", COMMANDS_PATH, body=request.model_dump_json(), request_timeout=self._command_timeout),
            RpcResponse(
                CommandResponse,
                "command answer",
                max_bytes=MAX_COMMAND_RESPONSE_BYTES,
                oversized_message="agent answer is too large",
            ),
        )

    async def ensure_image(self, address: AgentAddress, *, sha256: str, source: Path, size: int) -> None:
        """
        Make sure the agent caches an image, uploading it if it does not.

        The agent verifies length and digest before keeping the file, and the pin is
        checked before the first byte is sent.

        :param address: agent origin and certificate pin.
        :param sha256: the image artifact's digest.
        :param source: the artifact on the backend's disk.
        :param size: its length.
        :raises AgentError: if the agent cannot be reached or refuses the image.
        """
        await self.ensure_image_stream(address, sha256=sha256, size=size, chunks_factory=lambda: file_chunks(source))

    async def ensure_image_stream(
        self,
        address: AgentAddress,
        *,
        sha256: str,
        size: int,
        chunks_factory: Callable[[], AsyncIterator[bytes]],
    ) -> None:
        """
        Ensure the agent caches an image, streaming from ``chunks_factory()`` on cache miss.

        :param address: agent origin and certificate pin.
        :param sha256: the image artifact's digest.
        :param size: exact byte length.
        :param chunks_factory: callable returning the upload byte stream if absent on the agent.
        :raises AgentError: if the agent cannot be reached or refuses the image.
        """
        client = await self._client(address.endpoint, address.pin, traffic="bulk")
        url = f"{address.endpoint.rstrip('/')}{IMAGES_PATH}/{sha256}"
        try:
            known = await client.head(url)
            has_cached_image = known.status_code == httpx.codes.OK and known.headers.get("x-image-bytes") == str(size)
            if has_cached_image:
                return

            response = await client.put(
                url,
                content=chunks_factory(),
                headers={"content-length": str(size)},
                timeout=self._timeouts(IMAGE_UPLOAD_TIMEOUT),
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise AgentError(f"image transfer failed: {error_summary(error)}") from error

    @asynccontextmanager
    async def console(self, endpoint: str, *, pin: bytes, grant: ConsoleGrant) -> AsyncIterator[ClientConnection]:
        """
        Open a console channel to an agent and have it accept a grant.

        :param endpoint: Agent origin.
        :param pin: Expected certificate fingerprint.
        :param grant: What the backend asks the agent to relay.
        :yields: Authorized agent console WebSocket.
        """
        async with self._agent_channel(AgentAddress(endpoint, pin), grant) as channel:
            yield channel

    async def aclose(self) -> None:
        """
        Close every connection pool.
        """
        await self._connections.close()

    @asynccontextmanager
    async def _agent_channel(
        self, address: AgentAddress, grant: ConsoleGrant | MediaGrant
    ) -> AsyncIterator[ClientConnection]:
        """
        Connect over mTLS and verify the pin before disclosing a grant.

        :param address: Pinned agent origin.
        :param grant: Console or browser media authorization.
        :raises AgentError: If the agent cannot be reached or refuses.
        :yields: Authorized agent channel with bounded frames.
        """
        media = isinstance(grant, MediaGrant)
        path = MEDIA_PATH if media else CONSOLE_PATH
        url = "wss://" + address.endpoint.removeprefix("https://").rstrip("/") + path
        try:
            channel = await connect(
                url,
                ssl=self._context,
                max_size=MAX_MEDIA_CHUNK if media else MAX_FRAME_BYTES * 2,
                max_queue=1 if media else 16,
                proxy=None,
                open_timeout=self._timeout,
                compression=None if media else "deflate",
                ping_interval=20 if media else None,
            )
        except (OSError, WebSocketException, TimeoutError) as error:
            kind = "browser media" if media else "console"
            raise AgentError(f"{kind} request failed: {type(error).__name__}") from error

        try:
            async with asyncio.timeout(self._timeout):
                await verify_channel(channel, address.pin, grant)

            yield channel
        except TimeoutError as error:
            raise AgentError("agent channel timed out") from error
        finally:
            await channel.close()

    async def _request_model[ModelT: BaseModel](
        self, address: AgentAddress, request: RpcRequest, response: RpcResponse[ModelT]
    ) -> ModelT:
        """
        Send a request and parse a single Pydantic model response.

        :param address: agent origin and certificate pin.
        :param request: HTTP method, path, and optional body and timeout.
        :param response: expected model and validation limits.
        :raises AgentError: on transport, size limit, or validation failure.
        """
        content = await self._send(address, request)
        if response.max_bytes is not None and len(content) > response.max_bytes:
            raise AgentError(response.oversized_message or f"agent {response.label} is too large")

        try:
            return response.model.model_validate_json(content)
        except ValidationError as error:
            raise AgentError(f"agent sent an invalid {response.label}") from error

    async def _request_list[ItemT](
        self, address: AgentAddress, request: RpcRequest, response: RpcResponse[list[ItemT]]
    ) -> list[ItemT]:
        """
        Send a request and parse a JSON array of typed models.

        :param address: agent origin and certificate pin.
        :param request: HTTP method, path, and optional body and timeout.
        :param response: expected element model and validation label.
        :raises AgentError: on transport or validation failure.
        """
        content = await self._send(address, request)
        try:
            adapter = TypeAdapter(response.model)
            return adapter.validate_json(content)
        except ValidationError as error:
            raise AgentError(f"agent sent an invalid {response.label}") from error

    async def _send(self, address: AgentAddress, request: RpcRequest) -> bytes:
        """
        Make one request to the pinned agent and return the body.

        :param address: agent origin and certificate pin.
        :param request: HTTP method, path, and optional request data and timeout.
        :raises AgentError: if the request fails in any way.
        """
        observe = request.path == OBSERVATION_PATH or request.path.startswith(DOMAIN_OBSERVATIONS_PATH)
        traffic: Traffic = "observe" if observe else "control"
        client = await self._client(address.endpoint, address.pin, traffic=traffic)

        headers = {"content-type": "application/json"} if request.body is not None else None
        effective_timeout = self._timeout if request.request_timeout is None else request.request_timeout
        try:
            response = await client.request(
                request.method,
                address.endpoint.rstrip("/") + request.path,
                content=request.body,
                headers=headers,
                params=request.params,
                timeout=self._timeouts(effective_timeout),
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise AgentError(f"agent request failed: {error_summary(error)}") from error

        return response.content

    async def _client(self, endpoint: str, pin: bytes, *, traffic: Traffic = OBSERVE_TRAFFIC) -> httpx.AsyncClient:
        """
        Return a pinned connection pool for the selected traffic class.

        :param endpoint: Agent origin.
        :param pin: Expected certificate SHA-256 fingerprint.
        :param traffic: Connection class.
        :return: Shared pinned client.
        """
        return await self._connections.get(endpoint, pin, traffic)

    def _timeouts(self, duration: float) -> httpx.Timeout:
        """
        Apply independent connection and pool deadlines.

        :param duration: Read and write duration.
        :return: Transport timeouts.
        """
        return self._connections.timeouts(duration)

    async def _open_stream(self, endpoint: str, pin: bytes, path: str, *, error_prefix: str) -> AsyncIterator[bytes]:
        """
        Open a streaming GET response and validate HTTP status before yielding chunks.

        :param endpoint: agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param path: request path.
        :param error_prefix: context prefix for transport/HTTP errors.
        """
        client = await self._client(endpoint, pin, traffic="bulk")
        url = f"{endpoint.rstrip('/')}{path}"
        stack = AsyncExitStack()
        try:
            response = await stack.enter_async_context(
                client.stream("GET", url, timeout=self._timeouts(IMAGE_UPLOAD_TIMEOUT))
            )
            await check_stream_status(response)
        except httpx.HTTPError as error:
            await stack.aclose()
            raise AgentError(f"{error_prefix}: {error_summary(error)}") from error

        from virtbyte_backend.integrations.agent.transport import IMAGE_BLOCK

        async def _chunks() -> AsyncIterator[bytes]:
            """
            Yield downloaded chunks and always close the underlying stream.

            :yields: The next byte chunk of the stream.
            """
            try:
                async for chunk in response.aiter_bytes(IMAGE_BLOCK):
                    if chunk:
                        yield chunk
            except httpx.HTTPError as error:
                raise AgentError(f"{error_prefix}: {error_summary(error)}") from error
            finally:
                await stack.aclose()

        return _chunks()
