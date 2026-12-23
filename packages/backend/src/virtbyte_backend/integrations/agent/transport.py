"""
Pinned mutual-TLS HTTP and WebSocket transport primitives for agent connections.
"""

import asyncio
import hashlib
import logging
import ssl
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Final

import httpcore
import httpx
from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import WebSocketException

from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.console import ConsoleAnswer, ConsoleGrant

__all__ = [
    "IMAGE_BLOCK",
    "AgentError",
    "PinnedTransport",
    "SocketOption",
    "check_stream_status",
    "error_summary",
    "file_chunks",
    "verify_channel",
]

IMAGE_BLOCK: Final[int] = 1 << 20
MAX_ERROR_BODY_BYTES: Final[int] = 16 << 10
MAX_ERROR_DETAIL: Final[int] = 256
LOGGER = logging.getLogger(__name__)

# The socket option shapes httpcore passes through to the operating system.
type SocketOption = tuple[int, int, int] | tuple[int, int, bytes | bytearray] | tuple[int, int, None, int]


class AgentError(VirtbyteError):
    """
    The agent could not be reached, or it answered with an error.
    """


class PinnedTransport(httpx.AsyncHTTPTransport):
    """
    An HTTP transport whose connections must present one certificate.
    """

    def __init__(self, context: ssl.SSLContext, pin: bytes, limits: httpx.Limits) -> None:
        """
        Create the transport.

        :param context: the TLS identity and trust to use.
        :param pin: the SHA-256 the server certificate must have.
        :param limits: Connection and keep-alive limits.
        """
        super().__init__(verify=context, limits=limits)
        # httpx offers no hook between the handshake and the first byte sent, so the
        # pool it builds is replaced by one with a pin-checking network backend.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=context,
            network_backend=_PinnedBackend(pin),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
        )


async def file_chunks(path: Path) -> AsyncIterator[bytes]:
    """
    Read a file in blocks without blocking the event loop.

    :param path: the file.
    :yields: The next byte chunk of the stream.
    """
    with path.open("rb") as handle:
        # layout-while: Read file blocks asynchronously until EOF without blocking the event loop.
        while block := await asyncio.to_thread(handle.read, IMAGE_BLOCK):
            yield block


async def verify_channel(channel: ClientConnection, pin: bytes, grant: ConsoleGrant | MediaGrant) -> None:
    """
    Check the agent's certificate, then send the grant and read the verdict.

    :param channel: the open connection.
    :param pin: the SHA-256 the agent's certificate must have.
    :param grant: what the backend asks the agent to relay.
    :raises AgentError: on a wrong certificate, a refusal or a bad answer.
    """
    ssl_object = channel.transport.get_extra_info("ssl_object")
    der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    if der is None or hashlib.sha256(der).digest() != pin:
        raise AgentError("agent certificate does not match its pin")

    try:
        await channel.send(grant.model_dump_json())
        answer = ConsoleAnswer.model_validate_json(await channel.recv())
    except (WebSocketException, ValidationError, TypeError) as error:
        raise AgentError("the agent gave no valid console answer") from error

    if not answer.ok:
        raise AgentError(answer.error or "the agent refused the console")


async def check_stream_status(response: httpx.Response) -> None:
    """
    Read a bounded error body before checking a streaming response's status.

    :param response: open streaming response.
    """
    if 400 <= response.status_code < 500 and not response.is_stream_consumed:
        # Keep the error body bounded even if the agent returns a large stream.
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=MAX_ERROR_BODY_BYTES):
            body.extend(chunk)
            if len(body) > MAX_ERROR_BODY_BYTES:
                break

        if len(body) <= MAX_ERROR_BODY_BYTES:
            buffered = httpx.Response(response.status_code, content=bytes(body), request=response.request)
            buffered.raise_for_status()

    response.raise_for_status()


def error_summary(error: httpx.HTTPError) -> str:
    """
    Return a short description of a transport or status error.

    :param error: what httpx raised.
    :return: A short description of a transport or status error.
    """
    LOGGER.warning("Agent HTTP failure: %s", type(error).__name__, exc_info=error)
    if isinstance(error, httpx.HTTPStatusError):
        response = error.response
        code = response.status_code
        if 400 <= code < 500:
            detail = _response_detail(response)
            if detail:
                return f"HTTP {code}: {detail}"

        if code >= 500:
            return f"agent could not complete the operation (HTTP {code})"

        return f"agent rejected the request (HTTP {code})"

    if isinstance(error, httpx.TimeoutException):
        return "agent did not respond in time"

    if isinstance(error, httpx.ConnectError):
        if str(error) == "agent certificate does not match its pin":
            return str(error)

        return "could not establish a secure connection to the agent"

    return "communication with the agent failed"


def _response_detail(response: httpx.Response) -> str | None:
    """
    Extract only a short string detail from a buffered agent error response.

    :param response: agent rejection response.
    """
    try:
        if len(response.content) > MAX_ERROR_BODY_BYTES:
            return None

        payload = response.json()
    except ValueError, httpx.ResponseNotRead:
        return None

    if not isinstance(payload, dict) or not isinstance(payload.get("detail"), str):
        return None

    detail = " ".join(payload["detail"].split())
    return detail[:MAX_ERROR_DETAIL] or None


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    """
    Opens connections whose TLS handshake is checked against a pin.
    """

    def __init__(self, pin: bytes) -> None:
        """
        Create the backend.

        :param pin: the SHA-256 the server certificate must have.
        """
        self._inner = httpcore.AnyIOBackend()
        self._pin = pin

    # layout-parameters: httpcore.AsyncNetworkBackend requires this override signature.
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
        local_address: str | None = None,
        socket_options: Iterable[SocketOption] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """
        Open a TCP connection that checks the pin when TLS starts.

        :param host: the host to connect to.
        :param port: the port.
        :param timeout: seconds to wait.
        :param local_address: the address to bind, if any.
        :param socket_options: socket options to set.
        """
        stream = await self._inner.connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
        return _PinnedStream(stream, self._pin)

    async def sleep(self, seconds: float) -> None:
        """
        Pause, as the connection pool asks.

        :param seconds: how long.
        """
        await self._inner.sleep(seconds)


class _PinnedStream(httpcore.AsyncNetworkStream):
    """
    A connection that refuses to finish TLS with the wrong certificate.
    """

    def __init__(self, inner: httpcore.AsyncNetworkStream, pin: bytes) -> None:
        """
        Wrap a connection.

        :param inner: the plain or TLS connection.
        :param pin: the SHA-256 the server certificate must have.
        """
        self._inner = inner
        self._pin = pin

    async def read(
        self,
        max_bytes: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
    ) -> bytes:
        """
        Read from the connection.

        :param max_bytes: the most to read.
        :param timeout: seconds to wait.
        :return: From the connection.
        """
        return await self._inner.read(max_bytes, timeout)

    async def write(
        self,
        buffer: bytes,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
    ) -> None:
        """
        Write to the connection.

        :param buffer: the bytes.
        :param timeout: seconds to wait.
        """
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        """
        Close the connection.
        """
        await self._inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore's signature
    ) -> httpcore.AsyncNetworkStream:
        """
        Run the TLS handshake and check the server's certificate against the pin.

        :param ssl_context: the TLS configuration.
        :param server_hostname: the name to verify.
        :param timeout: seconds to wait.
        :raises httpcore.ConnectError: if the certificate is not the pinned one.
        """
        secured = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        ssl_object = secured.get_extra_info("ssl_object")
        der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
        if der is None or hashlib.sha256(der).digest() != self._pin:
            await secured.aclose()
            raise httpcore.ConnectError("agent certificate does not match its pin")

        return secured

    def get_extra_info(self, info: str) -> object:
        """
        Return connection details.

        :param info: the name of the detail.
        :return: Connection details.
        """
        return self._inner.get_extra_info(info)
