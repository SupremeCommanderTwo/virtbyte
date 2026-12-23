"""
Independent pinned HTTP pools for command, observation and bulk traffic.
"""

import asyncio
import ssl
from dataclasses import dataclass
from typing import Final, Literal

import httpx

from virtbyte_backend.integrations.agent.transport import PinnedTransport

__all__ = ["OBSERVE_TRAFFIC", "AgentConnections", "Traffic", "TransportOptions"]

type Traffic = Literal["observe", "control", "bulk"]
OBSERVE_TRAFFIC: Final[Traffic] = "observe"


@dataclass(frozen=True, slots=True)
class TransportOptions:
    """
    Per-agent connection pool limits and connection timeout policy.
    """

    rpc_connections: int = 16
    bulk_connections: int = 4
    keep_alive: float = 45.0
    connect_timeout: float = 3.0
    pool_timeout: float = 3.0


class AgentConnections:
    """
    Own bounded per-origin HTTP pools and invalidate all traffic classes on pin rotation.
    """

    def __init__(self, context: ssl.SSLContext, options: TransportOptions, timeout: float) -> None:
        """
        Configure pinned transport pools.

        :param context: mTLS context.
        :param options: Connection limits and timeout policy.
        :param timeout: Default response timeout.
        """
        self._context = context
        self._options = options
        self._timeout = timeout
        self._clients: dict[tuple[str, Traffic], tuple[bytes, httpx.AsyncClient]] = {}
        self._lock = asyncio.Lock()

    async def get(self, endpoint: str, pin: bytes, traffic: Traffic) -> httpx.AsyncClient:
        """
        Reuse a connection pool for the exact endpoint and pin.

        :param endpoint: Agent origin.
        :param pin: Expected leaf certificate fingerprint.
        :param traffic: Connection class.
        :return: Pinned client for the selected traffic class.
        """
        origin = endpoint.rstrip("/")
        key = (origin, traffic)
        async with self._lock:
            await self._rotate(origin, pin)
            cached = self._clients.get(key)
            if cached is not None:
                return cached[1]

            client = self._build(pin, traffic)
            self._clients[key] = (pin, client)
            return client

    def timeouts(self, duration: float) -> httpx.Timeout:
        """
        Use short connection and pool waits independently of operation duration.

        :param duration: Read and write timeout in seconds.
        :return: Transport timeout settings.
        """
        return httpx.Timeout(duration, connect=self._options.connect_timeout, pool=self._options.pool_timeout)

    async def close(self) -> None:
        """
        Close every pinned connection pool.
        """
        for _, client in self._clients.values():
            await client.aclose()

        self._clients.clear()

    async def _rotate(self, origin: str, pin: bytes) -> None:
        """
        Invalidate all connections that no longer have the requested pin.

        :param origin: Normalized agent origin.
        :param pin: Current certificate fingerprint.
        """
        obsolete = [key for key, cached in self._clients.items() if key[0] == origin and cached[0] != pin]
        for key in obsolete:
            _, client = self._clients.pop(key)
            await client.aclose()

    def _build(self, pin: bytes, traffic: Traffic) -> httpx.AsyncClient:
        """
        Create a pool with limits appropriate to the traffic class.

        :param pin: Expected leaf certificate fingerprint.
        :param traffic: Connection class.
        :return: New pinned HTTP client.
        """
        count = self._options.bulk_connections if traffic == "bulk" else self._options.rpc_connections
        limits = httpx.Limits(
            max_connections=count, max_keepalive_connections=count, keepalive_expiry=self._options.keep_alive
        )
        return httpx.AsyncClient(
            transport=PinnedTransport(self._context, pin, limits),
            timeout=self.timeouts(self._timeout),
            follow_redirects=False,
        )
