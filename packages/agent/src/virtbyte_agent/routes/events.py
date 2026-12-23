"""
``GET /v1/events`` and ``GET /v1/events/stream``: real-time hypervisor events over mTLS.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from virtbyte_agent.dependencies import get_event_hub
from virtbyte_agent.services.events import HypervisorEventHub, TooManySubscribersError
from virtbyte_contracts.agent import EVENTS_PATH, EVENTS_STREAM_PATH
from virtbyte_contracts.events import DEFAULT_EVENT_CURSOR, DEFAULT_EVENT_LIMIT, HypervisorEventFeed

__all__ = ["router"]

MAX_FETCH_LIMIT: Final[int] = 500
STREAM_HEARTBEAT_SECONDS: Final[float] = 15.0

router = APIRouter()


@router.get(EVENTS_PATH, response_model=HypervisorEventFeed)
async def read_events(
    hub: Annotated[HypervisorEventHub, Depends(get_event_hub)],
    after_seq: Annotated[int, Query(ge=0)] = DEFAULT_EVENT_CURSOR,
    limit: Annotated[int, Query(ge=1, le=MAX_FETCH_LIMIT)] = DEFAULT_EVENT_LIMIT,
) -> HypervisorEventFeed:
    """
    Return buffered hypervisor events strictly after ``after_seq``.

    :param hub: agent hypervisor event hub.
    :param after_seq: last consumed event sequence number.
    :param limit: maximum events to return.
    :return: Buffered hypervisor events strictly after ``after_seq``.
    """
    return hub.since(after_seq=after_seq, limit=limit)


@router.get(EVENTS_STREAM_PATH)
async def stream_events(
    request: Request,
    hub: Annotated[HypervisorEventHub, Depends(get_event_hub)],
    after_seq: Annotated[int, Query(ge=0)] = DEFAULT_EVENT_CURSOR,
) -> StreamingResponse:
    """
    Stream normalized hypervisor events as Server-Sent Events (SSE) after ``after_seq``.

    :param request: active HTTP request for disconnect checks.
    :param hub: agent hypervisor event hub.
    :param after_seq: last consumed event sequence number.
    """
    stack = AsyncExitStack()
    try:
        stream = await stack.enter_async_context(hub.subscribe(after_seq=after_seq))
    except TooManySubscribersError as error:
        await stack.aclose()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error

    async def _body() -> AsyncIterator[bytes]:
        """
        Yield the next item from the active stream.

        :yields: The next byte chunk of the stream.
        """
        iterator = aiter(stream)
        pending = asyncio.ensure_future(anext(iterator))
        try:
            # layout-while: Keep a single pending read alive across SSE heartbeats.
            while not await request.is_disconnected():
                done, _ = await asyncio.wait({pending}, timeout=STREAM_HEARTBEAT_SECONDS)
                if not done:
                    yield b": keepalive\n\n"
                    continue

                try:
                    event = pending.result()
                except StopAsyncIteration:
                    break

                payload = event.model_dump_json()
                yield f"id: {event.seq}\nevent: hypervisor\ndata: {payload}\n\n".encode()
                pending = asyncio.ensure_future(anext(iterator))
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            await stack.aclose()

    return StreamingResponse(
        _body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
