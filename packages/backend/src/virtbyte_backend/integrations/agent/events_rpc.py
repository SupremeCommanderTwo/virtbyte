"""
Real-time hypervisor event feed and SSE stream client methods for ``AgentClient``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final
from uuid import UUID

import httpx
from pydantic import ValidationError

from virtbyte_backend.integrations.agent.base import (
    MAX_OBSERVATION_BYTES,
    AgentAddress,
    AgentClientBase,
    RpcRequest,
    RpcResponse,
)
from virtbyte_backend.integrations.agent.transport import AgentError, error_summary
from virtbyte_contracts.agent import DOMAIN_OBSERVATIONS_PATH, EVENTS_PATH, EVENTS_STREAM_PATH, OBSERVATION_PATH
from virtbyte_contracts.events import DEFAULT_EVENT_CURSOR, DEFAULT_EVENT_LIMIT, HypervisorEvent, HypervisorEventFeed
from virtbyte_contracts.observation import NodeObservation, ObservedVm

__all__ = ["MAX_EVENT_LINE_BYTES", "EventAgentMixin"]

MAX_EVENT_LINE_BYTES: Final[int] = 64 << 10


class EventAgentMixin(AgentClientBase):
    """
    Agent RPC methods for fetching buffered and live-streamed libvirt events over mTLS.
    """

    async def observe(self, endpoint: str, *, pin: bytes) -> NodeObservation:
        """
        Ask an agent for a fresh observation.

        :param endpoint: the agent's origin, for example ``https://host:8443``.
        :param pin: the SHA-256 of the certificate the agent must present.
        :raises AgentError: if the agent is unreachable, presents another certificate,
            answers with an error, or sends an invalid or oversized observation.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", OBSERVATION_PATH),
            RpcResponse(
                NodeObservation,
                "observation",
                max_bytes=MAX_OBSERVATION_BYTES,
                oversized_message="agent observation is too large",
            ),
        )

    async def observe_domain(self, address: AgentAddress, domain_uuid: UUID) -> ObservedVm:
        """
        Read one domain through the pinned monitoring API after a state event.

        :param address: Pinned agent origin.
        :param domain_uuid: Libvirt domain identity.
        :return: Current domain observation.
        """
        return await self._request_model(
            address,
            RpcRequest("GET", f"{DOMAIN_OBSERVATIONS_PATH}/{domain_uuid}"),
            RpcResponse(ObservedVm, "domain observation", max_bytes=64 << 10),
        )

    async def events(
        self, endpoint: str, *, pin: bytes, after_seq: int = DEFAULT_EVENT_CURSOR, limit: int = DEFAULT_EVENT_LIMIT
    ) -> HypervisorEventFeed:
        """
        Fetch buffered hypervisor events strictly after ``after_seq``.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param after_seq: last sequence cursor seen by the caller.
        :param limit: maximum events to retrieve.
        :raises AgentError: if the agent fails or returns malformed event data.
        :return: Buffered hypervisor events strictly after ``after_seq``.
        """
        params = {"after_seq": str(after_seq), "limit": str(limit)}
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", EVENTS_PATH, params=params),
            RpcResponse(HypervisorEventFeed, "hypervisor events"),
        )

    @asynccontextmanager
    async def stream_events(
        self, endpoint: str, *, pin: bytes, after_seq: int = DEFAULT_EVENT_CURSOR
    ) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
        """
        Subscribe to the agent's real-time Server-Sent Events feed over pinned mTLS.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param after_seq: last sequence cursor seen by the caller.
        :raises AgentError: if connection fails, pin mismatches, or HTTP status indicates failure.
        :yields: An iterator delivering hypervisor events until the subscription closes.
        """
        client = await self._client(endpoint, pin)
        url = f"{endpoint.rstrip('/')}{EVENTS_STREAM_PATH}"
        stream_timeout = httpx.Timeout(self._timeout, read=None)

        try:
            async with client.stream(
                "GET",
                url,
                params={"after_seq": str(after_seq)},
                headers={"accept": "text/event-stream"},
                timeout=stream_timeout,
            ) as response:
                response.raise_for_status()

                yield _parse_sse_events(response.aiter_lines())
        except httpx.HTTPError as error:
            raise AgentError(f"event stream failed: {error_summary(error)}") from error


async def _parse_sse_events(lines: AsyncIterator[str]) -> AsyncIterator[HypervisorEvent]:
    """
    Parse validated ``HypervisorEvent`` records from an SSE line stream.

    :param lines: raw decoded text lines from the SSE response.
    :yields: A hypervisor event in stream order.
    """
    data_lines: list[str] = []
    byte_count = 0

    async for line in lines:
        if not line:
            if not data_lines:
                continue

            payload = "\n".join(data_lines)
            data_lines.clear()
            byte_count = 0
            yield _decode_event(payload)
            continue

        if line.startswith("data:"):
            chunk = line[5:].lstrip(" ")
            byte_count += len(chunk.encode("utf-8"))
            if byte_count > MAX_EVENT_LINE_BYTES:
                raise AgentError("hypervisor event frame exceeds maximum size")

            data_lines.append(chunk)


def _decode_event(payload: str) -> HypervisorEvent:
    """
    Validate the assembled SSE event payload.

    :param payload: JSON text of one event.
    """
    try:
        return HypervisorEvent.model_validate_json(payload)
    except ValidationError as error:
        raise AgentError("agent sent an invalid hypervisor event") from error
