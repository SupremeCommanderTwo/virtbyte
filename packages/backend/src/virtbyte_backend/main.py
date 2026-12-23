"""
The two applications: the browser API and the enrollment listener.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from virtbyte_backend.domain.clock import Clock, utc_now
from virtbyte_backend.errors import install_error_handlers
from virtbyte_backend.lifespan import ServingOptions, serving
from virtbyte_backend.observability.frontend import mount_frontend
from virtbyte_backend.observability.http_metrics import HttpMetrics, MetricsMiddleware
from virtbyte_backend.routes import ROUTERS
from virtbyte_backend.routes import enrollment as enrollment_api
from virtbyte_backend.routes import identity as auth_api
from virtbyte_backend.security.metrics_token import MetricsAccess
from virtbyte_backend.services.browser_media import MediaProxy
from virtbyte_backend.services.metrics import MetricsExporter
from virtbyte_backend.settings import BackendSettings

__all__ = ["create_app", "create_bootstrap_app"]


def create_app(
    settings: BackendSettings,
    *,
    oidc_transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = utc_now,
    collect: bool = True,
) -> FastAPI:
    """
    Build the browser-facing application.

    :param settings: the validated configuration.
    :param oidc_transport: replaces the network towards the OIDC provider (tests).
    :param clock: the source of the current time (tests).
    :param collect: whether to start the background workers when configured.
    :return: The browser-facing application.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """
        Create the shared objects at startup and release them at shutdown.

        :param app: the application being started.
        :yields: None while the application resource scope is active.
        """
        async with serving(app, settings, ServingOptions(clock, collect, oidc_transport)):
            state = app.state
            state.metrics_exporter = MetricsExporter(state.database, state.policy, clock, state.http_metrics.registry)
            yield

    app = FastAPI(title="Virtbyte", version="0.1.0", lifespan=lifespan)

    app.middleware("http")(auth_api.harden_auth_responses)
    app.state.media_proxy = MediaProxy(settings)
    app.state.http_metrics = HttpMetrics()
    app.state.metrics_access = MetricsAccess.from_settings(settings)

    app.add_middleware(MetricsMiddleware, metrics=app.state.http_metrics)

    install_error_handlers(app)

    for router in ROUTERS:
        app.include_router(router)

    # The catch-all page route must come after every real route.
    if settings.frontend_dir is not None:
        mount_frontend(app, settings.frontend_dir)

    return app


def create_bootstrap_app(settings: BackendSettings, *, clock: Clock = utc_now) -> FastAPI:
    """
    Build the enrollment application served over server-authenticated TLS.

    It has no browser cookies and no CSRF: its only authority is the invitation
    token, presented after the agent verified this listener's pinned certificate.

    :param settings: the validated configuration.
    :param clock: the source of the current time (tests).
    :return: The enrollment application served over server-authenticated TLS.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """
        Create the shared objects at startup and release them at shutdown.

        :param app: the application being started.
        :yields: None while the application resource scope is active.
        """
        async with serving(app, settings, ServingOptions(clock, workers=False)):
            yield

    app = FastAPI(title="Virtbyte enrollment", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(app)
    enrollment_api.attach_bootstrap(app)
    return app
