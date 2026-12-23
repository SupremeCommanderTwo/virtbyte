"""
The agent application. It observes; changing guests and relaying consoles need an explicit opt-in.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from virtbyte_agent.errors import install_error_handlers
from virtbyte_agent.lifespan import (
    AgentComponents,
    ClientFactory,
    serving,
)
from virtbyte_agent.routes import (
    browser_media,
    commands,
    console,
    events,
    guest_device,
    host_lifecycle,
    images,
    networking,
    observation,
    storage,
)

__all__ = ["create_app"]


def create_app(client_factory: ClientFactory, components: AgentComponents | None = None) -> FastAPI:
    """
    Build the agent application.

    :param client_factory: opens the libvirt connection at startup.
    :param components: explicitly configured optional component factories and archive store.
    :return: application that closes its resources when it stops.
    """

    components = components or AgentComponents()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """
        Open what the agent runs with for the life of the application.

        :param app: the application being started.
        :yields: None while the application resource scope is active.
        """
        async with serving(app, client_factory, components):
            yield

    app = FastAPI(title="Virtbyte agent", version="1", lifespan=lifespan)
    install_error_handlers(app)

    app.include_router(observation.router)
    app.include_router(events.router)
    if components.console_factory is not None:
        app.include_router(console.router)
    if components.browser_media_factory is not None:
        app.include_router(browser_media.router)
    if components.executor_factory is not None:
        app.include_router(images.router)
        app.include_router(commands.router)

    if components.network_factory is not None:
        app.include_router(networking.router)
    if components.storage_factory is not None or components.ova_store is not None:
        app.include_router(storage.router)
    if components.host_lifecycle_factory is not None:
        app.include_router(host_lifecycle.router)
    if components.guest_device_factory is not None:
        app.include_router(guest_device.router)
    return app
