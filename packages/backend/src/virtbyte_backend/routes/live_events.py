"""
Real-time SSE endpoints streaming tenant-isolated hypervisor and VM state change events.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from virtbyte_backend.dependencies import (
    current_principal,
    get_live_events,
    get_project_service,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.live_events import LiveEventBus, TooManyEventSubscribersError
from virtbyte_backend.services.projects import ProjectService

__all__ = ["project_router", "router"]

MAX_RECENT_LIMIT: Final[int] = 200
MAX_REPLAY: Final[int] = 100
HEARTBEAT_SECONDS: Final[float] = 15.0

router = APIRouter(prefix="/api/v1/events", tags=["events"])
project_router = APIRouter(prefix="/api/v1/projects/{project_id}/events", tags=["events"])


@router.get("/recent")
async def list_recent_live_events(
    principal: Annotated[Principal, Depends(current_principal)],
    live_events: Annotated[LiveEventBus, Depends(get_live_events)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    project_id: UUID | None = None,
    limit: int = Query(50, ge=1, le=MAX_RECENT_LIMIT),
) -> list[LiveEventNotice]:
    """
    Return recent live hypervisor events, scoped to one project or cluster-wide for admins.

    :param principal: signed-in caller.
    :param live_events: in-memory live event bus.
    :param projects: validates project membership when scoped to a project.
    :param project_id: optional project UUID scope; omitted requires platform admin.
    :param limit: maximum notices to return.
    :return: Recent live hypervisor events, scoped to one project or cluster-wide for admins.
    """
    await _authorize_scope(principal, projects, project_id)
    return [
        _visible_notice(notice, principal.is_scoped_to_own(project_id) if project_id else False)
        for notice in live_events.recent(project_id=project_id, admin=principal.platform_admin, limit=limit)
    ]


@router.get("/stream")
async def stream_live_events(
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    live_events: Annotated[LiveEventBus, Depends(get_live_events)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    project_id: UUID | None = None,
    replay: int = Query(20, ge=0, le=MAX_REPLAY),
) -> StreamingResponse:
    """
    Stream live hypervisor events as Server-Sent Events (SSE) for admins or a scoped project.

    :param request: active request for disconnect checks.
    :param principal: signed-in caller.
    :param live_events: in-memory live event bus.
    :param projects: validates project membership when scoped to a project.
    :param project_id: optional project UUID filter; omitted requires platform admin.
    :param replay: recent events to emit immediately upon connect.
    """
    await _authorize_scope(principal, projects, project_id)
    return await _open_sse_stream(
        request,
        live_events,
        _EventScope(
            project_id, principal.platform_admin, principal.is_scoped_to_own(project_id) if project_id else False
        ),
        replay=replay,
    )


@project_router.get("/recent")
async def list_project_recent_live_events(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    live_events: Annotated[LiveEventBus, Depends(get_live_events)],
    limit: int = Query(50, ge=1, le=MAX_RECENT_LIMIT),
) -> list[LiveEventNotice]:
    """
    Return recent live hypervisor events for VMs belonging to ``project_id``.

    :param project_id: owning project UUID.
    :param principal: signed-in caller.
    :param live_events: in-memory live event bus.
    :param limit: maximum notices to return.
    :return: Recent live hypervisor events for VMs belonging to ``project_id``.
    """
    return [
        _visible_notice(notice, principal.is_scoped_to_own(project_id) if project_id else False)
        for notice in live_events.recent(project_id=project_id, admin=principal.platform_admin, limit=limit)
    ]


@project_router.get("/stream")
async def stream_project_live_events(
    project_id: UUID,
    request: Request,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    live_events: Annotated[LiveEventBus, Depends(get_live_events)],
    replay: int = Query(20, ge=0, le=MAX_REPLAY),
) -> StreamingResponse:
    """
    Stream live hypervisor events as SSE for VMs belonging to ``project_id``.

    :param project_id: owning project UUID.
    :param request: active request for disconnect checks.
    :param principal: signed-in caller.
    :param live_events: in-memory live event bus.
    :param replay: recent events to emit immediately upon connect.
    """
    return await _open_sse_stream(
        request,
        live_events,
        _EventScope(
            project_id, principal.platform_admin, principal.is_scoped_to_own(project_id) if project_id else False
        ),
        replay=replay,
    )


async def _authorize_scope(principal: Principal, projects: ProjectService, project_id: UUID | None) -> None:
    """
    Require ``Permission.VIEW`` when ``project_id`` is provided, else platform admin.

    :param principal: signed-in caller.
    :param projects: project membership validator.
    :param project_id: optional project UUID filter.
    """
    if project_id is not None:
        await projects.require_permission(principal, project_id, Permission.VIEW)
        return

    if not principal.platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "platform admin required")


@dataclass(frozen=True, slots=True)
class _EventScope:
    """
    Authorized project filter and platform-admin status for SSE subscriptions.
    """

    project_id: UUID | None
    admin: bool
    own: bool = False


async def _open_sse_stream(
    request: Request,
    live_events: LiveEventBus,
    scope: _EventScope,
    *,
    replay: int,
) -> StreamingResponse:
    """
    Open a bounded SSE subscription before starting chunked HTTP transmission.

    :param request: active request for disconnect checks.
    :param live_events: in-memory live event bus.
    :param scope: authorized project filter and caller privilege.
    :param replay: max recent notices replayed immediately upon subscribe.
    """
    stack = AsyncExitStack()
    try:
        stream = await stack.enter_async_context(
            live_events.subscribe(project_id=scope.project_id, admin=scope.admin, replay=replay)
        )
    except TooManyEventSubscribersError as error:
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
                done, _ = await asyncio.wait({pending}, timeout=HEARTBEAT_SECONDS)
                if not done:
                    yield b": keepalive\n\n"
                    continue

                try:
                    notice = pending.result()
                except StopAsyncIteration:
                    break

                payload = _visible_notice(notice, scope.own).model_dump_json()
                yield f"id: {notice.seq}\nevent: hypervisor_event\ndata: {payload}\n\n".encode()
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


def _visible_notice(notice: LiveEventNotice, own: bool) -> LiveEventNotice:
    """
    Send only a project invalidation hint when a caller has object-scoped visibility.

    :param notice: Authorized project event.
    :param own: Whether the caller can view only owned or shared resources.
    :return: Scope-safe event notice.
    """
    if own and notice.source == "task":
        return notice.model_copy(update={"kind": "task.updated", "lifecycle": None, "vm_id": None, "task_id": None})

    return notice
