"""
The shared objects the lifespan keeps on ``app.state``, one small provider each.
"""

import asyncio
import uuid
from typing import Annotated

import httpx
from fastapi import Depends
from starlette.requests import HTTPConnection

from virtbyte_backend.db import Database
from virtbyte_backend.domain.bootstrap import BootstrapEndpoints
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.runtime_settings import build_image_tool
from virtbyte_backend.security.csrf import CsrfGuard
from virtbyte_backend.security.issuer import NodeIssuer
from virtbyte_backend.security.metrics_token import MetricsAccess
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.metrics import MetricsExporter
from virtbyte_backend.settings import BackendSettings
from virtbyte_backend.workers.images import ImageWorker, ImageWorkerOptions
from virtbyte_backend.workers.tasks import TaskEngine

__all__ = [
    "activate_image_store",
    "get_agent_client",
    "get_backend_id",
    "get_bootstrap_endpoints",
    "get_clock",
    "get_csrf",
    "get_database",
    "get_enrollment_pin",
    "get_image_store",
    "get_image_worker",
    "get_issuer",
    "get_live_events",
    "get_metrics_access",
    "get_metrics_exporter",
    "get_oidc",
    "get_oidc_transport",
    "get_policy",
    "get_settings",
    "get_task_engine",
    "get_upload_slots",
]


def get_metrics_access(connection: HTTPConnection) -> MetricsAccess | None:
    """
    Return configured scrape authorization, or ``None`` if metrics are disabled.

    :param connection: the request being served.
    :return: Configured scrape authorization, or ``None`` if metrics are disabled.
    """
    access: MetricsAccess | None = connection.app.state.metrics_access
    return access


def get_metrics_exporter(connection: HTTPConnection) -> MetricsExporter:
    """
    Return the application's shared metrics exporter.

    :param connection: the request being served.
    :return: The application's shared metrics exporter.
    """
    exporter: MetricsExporter = connection.app.state.metrics_exporter
    return exporter


def get_settings(connection: HTTPConnection) -> BackendSettings:
    """
    Return the validated configuration.

    :param connection: the request or WebSocket being served.
    :return: The validated configuration.
    """
    settings: BackendSettings = connection.app.state.settings
    return settings


def get_database(connection: HTTPConnection) -> Database:
    """
    Return the database engine and its session factory.

    :param connection: the request or WebSocket being served.
    :return: The database engine and its session factory.
    """
    database: Database = connection.app.state.database
    return database


def get_clock(connection: HTTPConnection) -> Clock:
    """
    Return the source of the current time.

    :param connection: the request or WebSocket being served.
    :return: The source of the current time.
    """
    clock: Clock = connection.app.state.clock
    return clock


def get_policy(connection: HTTPConnection) -> FreshnessPolicy:
    """
    Return the thresholds that turn a silent node suspect and then offline.

    :param connection: the request or WebSocket being served.
    """
    policy: FreshnessPolicy = connection.app.state.policy
    return policy


def get_csrf(connection: HTTPConnection) -> CsrfGuard:
    """
    Return the CSRF guard.

    :param connection: the request or WebSocket being served.
    :return: The CSRF guard.
    """
    csrf: CsrfGuard = connection.app.state.csrf
    return csrf


def get_oidc(connection: HTTPConnection) -> OidcProvider | None:
    """
    Return the OIDC client, or ``None`` in local mode.

    :param connection: the request or WebSocket being served.
    :return: The OIDC client, or ``None`` in local mode.
    """
    oidc: OidcProvider | None = connection.app.state.oidc
    return oidc


def get_oidc_transport(connection: HTTPConnection) -> httpx.AsyncBaseTransport | None:
    """
    Return the optional OIDC HTTP transport override used in tests.

    :param connection: the request or WebSocket being served.
    :return: The optional OIDC HTTP transport override used in tests.
    """
    transport: httpx.AsyncBaseTransport | None = getattr(connection.app.state, "oidc_transport", None)
    return transport


def get_issuer(connection: HTTPConnection) -> NodeIssuer | None:
    """
    Return the node certificate issuer, or ``None`` if enrollment is not configured.

    :param connection: the request or WebSocket being served.
    :return: The node certificate issuer, or ``None`` if enrollment is not configured.
    """
    issuer: NodeIssuer | None = connection.app.state.issuer
    return issuer


def get_enrollment_pin(connection: HTTPConnection) -> str | None:
    """
    Return the fingerprint agents pin for the enrollment listener, if there is one.

    :param connection: the request or WebSocket being served.
    :return: The fingerprint agents pin for the enrollment listener, if there is one.
    """
    pin: str | None = connection.app.state.enrollment_pin
    return pin


def get_agent_client(connection: HTTPConnection) -> AgentClient | None:
    """
    Return the mTLS client for agents, or ``None`` if the backend has no identity for them.

    :param connection: the request or WebSocket being served.
    :return: The mTLS client for agents, or ``None`` if the backend has no identity for them.
    """
    agents: AgentClient | None = connection.app.state.agents
    return agents


def get_image_store(connection: HTTPConnection) -> ImageStore | None:
    """
    Return the image directory, or ``None`` if image storage is not configured.

    :param connection: the request or WebSocket being served.
    :return: The image directory, or ``None`` if image storage is not configured.
    """
    store: ImageStore | None = connection.app.state.image_store
    return store


def get_task_engine(connection: HTTPConnection) -> TaskEngine | None:
    """
    Return the task engine, or ``None`` if the backend cannot call agents.

    :param connection: the request or WebSocket being served.
    :return: The task engine, or ``None`` if the backend cannot call agents.
    """
    engine: TaskEngine | None = connection.app.state.engine
    return engine


def get_image_worker(connection: HTTPConnection) -> ImageWorker | None:
    """
    Return the image validation worker, or ``None`` without image storage.

    :param connection: the request or WebSocket being served.
    :return: The image validation worker, or ``None`` without image storage.
    """
    worker: ImageWorker | None = connection.app.state.image_worker
    return worker


async def activate_image_store(connection: HTTPConnection, store: ImageStore) -> None:
    """
    Swap ``app.state.image_store`` live, wire the task engine, and start/restart image validation worker.

    :param connection: active HTTP connection bound to FastAPI app state.
    :param store: initialized private ``ImageStore`` instance.
    """
    state = connection.app.state
    state.image_store = store

    engine: TaskEngine | None = getattr(state, "engine", None)
    if engine is not None:
        engine.set_store(store)

    old_worker: ImageWorker | None = getattr(state, "image_worker", None)
    if old_worker is not None:
        await old_worker.stop()
        state.image_worker = None

    settings: BackendSettings = state.settings
    tool, _ = build_image_tool(settings)
    if getattr(state, "workers_enabled", False) and tool is not None:
        worker = ImageWorker(
            state.database, store, tool, ImageWorkerOptions(state.clock, settings.task_interval_seconds)
        )
        worker.start()
        state.image_worker = worker


def get_upload_slots(connection: HTTPConnection) -> asyncio.Semaphore:
    """
    Return the slots that bound how many uploads stream through the backend at once.

    :param connection: the request or WebSocket being served.
    :return: The slots that bound how many uploads stream through the backend at once.
    """
    slots: asyncio.Semaphore = connection.app.state.upload_slots
    return slots


def get_bootstrap_endpoints(settings: Annotated[BackendSettings, Depends(get_settings)]) -> BootstrapEndpoints:
    """
    Return the URLs that invitations hand out.

    :param settings: the validated configuration.
    :return: The URLs that invitations hand out.
    """
    return BootstrapEndpoints(settings.agent_local_url, settings.enrollment_local_url, settings.enrollment_public_url)


def get_backend_id(connection: HTTPConnection) -> uuid.UUID:
    """
    Return the identity of this backend process.

    :param connection: the request or WebSocket being served.
    :return: The identity of this backend process.
    """
    backend_id: uuid.UUID = connection.app.state.backend_id
    return backend_id


def get_live_events(connection: HTTPConnection) -> LiveEventBus:
    """
    Return the real-time live event pub/sub bus shared by SSE browser streams.

    :param connection: the request or WebSocket being served.
    :return: The real-time live event pub/sub bus shared by SSE browser streams.
    """
    bus: LiveEventBus = connection.app.state.live_events
    return bus
