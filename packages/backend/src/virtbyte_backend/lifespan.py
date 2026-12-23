"""
What lives as long as the backend: the shared objects on ``app.state`` and the background workers.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol
from uuid import UUID, uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from fastapi import FastAPI
from starlette.datastructures import State

from virtbyte_backend.collector_hooks import CollectorHooks, CollectorHookSettings
from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.integrations.agent.base import TlsIdentity, TransportOptions
from virtbyte_backend.integrations.image_store import ImageStore, StoreError
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.runtime_settings import build_image_tool, restore_db_image_store
from virtbyte_backend.security.csrf import CsrfGuard
from virtbyte_backend.security.issuer import NodeIssuer
from virtbyte_backend.services.images import MAX_CONCURRENT_UPLOADS
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.settings import BackendSettings, ConfigurationError
from virtbyte_backend.workers.collector import Collector, CollectorCallbacks, CollectorOptions
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_backend.workers.images import ImageWorker, ImageWorkerOptions
from virtbyte_backend.workers.tasks import TaskEngine, TaskEngineOptions

__all__ = ["ServingOptions", "Worker", "serving"]


class Worker(Protocol):
    """
    A loop that runs beside the HTTP server.
    """

    def start(self) -> None:
        """
        Begin running.
        """

    async def stop(self) -> None:
        """
        Stop and wait for the loop to end.
        """


@dataclass(frozen=True, slots=True)
class ServingOptions:
    """
    Runtime clock, background worker switch and optional test identity transport.
    """

    clock: Clock
    workers: bool
    oidc_transport: httpx.AsyncBaseTransport | None = None


@dataclass(frozen=True, slots=True)
class WorkerRuntime:
    """
    Shared resources for background workers in this backend replica.
    """

    settings: BackendSettings
    database: Database
    agents: AgentClient | None
    clock: Clock
    backend_id: UUID


@asynccontextmanager
async def serving(
    app: FastAPI,
    settings: BackendSettings,
    options: ServingOptions,
) -> AsyncIterator[None]:
    """
    Create the shared objects on ``app.state``, run the workers, and release everything at shutdown.

    :param app: the application being started.
    :param settings: the validated configuration.
    :param options: runtime clock, worker switch and optional identity transport.
    :raises ConfigurationError: if a configured file or tool is unusable.
    :yields: None while the application resource scope is active.
    """
    state = app.state
    state.workers_enabled = options.workers
    _open(state, settings, options.clock, options.oidc_transport)
    await restore_db_image_store(state, settings, options.clock, workers=options.workers)

    running = _workers(state) if options.workers else []
    for worker in running:
        worker.start()

    try:
        yield
    finally:
        await _release(state)


def _open(
    state: State, settings: BackendSettings, clock: Clock, oidc_transport: httpx.AsyncBaseTransport | None
) -> None:
    """
    Create every shared object.

    :param state: the application's state.
    :param settings: the validated configuration.
    :param clock: the source of the current time.
    :param oidc_transport: replaces the network towards the OIDC provider (tests).
    """
    state.settings = settings
    state.clock = clock
    state.database = Database(settings.database_url)
    state.backend_id = uuid4()
    state.upload_slots = asyncio.Semaphore(MAX_CONCURRENT_UPLOADS)

    state.policy = FreshnessPolicy(
        suspect_after=timedelta(seconds=settings.node_suspect_seconds),
        offline_after=timedelta(seconds=settings.node_offline_seconds),
    )
    state.csrf = CsrfGuard(public_origin=settings.public_origin, secret=settings.csrf_secret)
    state.oidc_transport = oidc_transport
    state.oidc = OidcProvider(settings, transport=oidc_transport) if settings.auth_mode == "oidc" else None

    state.issuer = _node_issuer(settings, clock)
    state.enrollment_pin = _enrollment_pin(settings)

    state.agents = _agent_client(settings)
    state.image_store = _image_store(settings)
    runtime = WorkerRuntime(settings, state.database, state.agents, clock, state.backend_id)
    state.live_events = LiveEventBus()

    state.engine = _task_engine(runtime, state.image_store, state.live_events)
    state.image_worker = _image_worker(settings, state.database, state.image_store, clock)

    state.collector = _collector(runtime, state.policy, state.engine)
    state.event_watcher = _event_watcher(runtime, state.live_events, state.collector)


def _workers(state: State) -> list[Worker]:
    """
    Return the workers this configuration has, in start order.

    :param state: the application's state.
    :return: The workers this configuration has, in start order.
    """
    candidates: list[Worker | None] = [state.collector, state.event_watcher, state.engine, state.image_worker]
    return [worker for worker in candidates if worker is not None]


async def _release(state: State) -> None:
    """
    Stop background work and close connections.

    :param state: the application's state.
    """
    for worker in _workers(state):
        await worker.stop()

    state.live_events.close()

    if state.agents is not None:
        await state.agents.aclose()

    if state.oidc is not None:
        await state.oidc.aclose()

    await state.database.dispose()


def _agent_client(settings: BackendSettings) -> AgentClient | None:
    """
    Build the client for agents, if the backend has an identity for them.

    :param settings: the validated configuration.
    :return: The client for agents, if the backend has an identity for them.
    """
    ca, cert, key = (settings.node_ca, settings.agent_client_cert, settings.agent_client_key)
    if ca is None or cert is None:
        return None

    if key is None:
        return None

    return AgentClient(
        TlsIdentity(ca, cert, key),
        timeout=settings.collector_timeout_seconds,
        command_timeout=settings.command_timeout_seconds,
        options=TransportOptions(
            rpc_connections=settings.agent_rpc_connections,
            bulk_connections=settings.agent_bulk_connections,
            keep_alive=settings.agent_keep_alive_seconds,
            connect_timeout=settings.agent_connect_timeout_seconds,
            pool_timeout=settings.agent_pool_timeout_seconds,
        ),
    )


def _image_store(settings: BackendSettings) -> ImageStore | None:
    """
    Open the image directory, if one is configured.

    :param settings: the validated configuration.
    :raises ConfigurationError: if the directory is unsafe.
    """
    if settings.image_dir is None:
        return None

    try:
        return ImageStore(settings.image_dir)
    except StoreError as error:
        raise ConfigurationError(str(error)) from error


def _image_worker(
    settings: BackendSettings, database: Database, store: ImageStore | None, clock: Clock
) -> ImageWorker | None:
    """
    Build the validation worker, which needs image storage and the sandbox.

    Without a usable sandbox the backend refuses to start rather than validate
    untrusted images unconfined.

    :param settings: the validated configuration.
    :param database: where versions are stored.
    :param store: where image bytes live, if configured.
    :param clock: the source of the current time.
    :raises ConfigurationError: if the tools are missing.
    :return: The validation worker, which needs image storage and the sandbox.
    """
    if store is None:
        return None

    tool, missing = build_image_tool(settings)
    if tool is None:
        raise ConfigurationError(f"image validation needs {', '.join(missing)}")

    return ImageWorker(database, store, tool, ImageWorkerOptions(clock, settings.task_interval_seconds))


def _task_engine(runtime: WorkerRuntime, store: ImageStore | None, live_events: LiveEventBus) -> TaskEngine | None:
    """
    Build the task engine, if the backend can call agents.

    :param runtime: shared worker resources.
    :param store: where image artifacts live, if configured.
    :param live_events: Project-scoped task progress notifications.
    :return: The task engine, if the backend can call agents.
    """
    if runtime.agents is None:
        return None

    return TaskEngine(
        runtime.database,
        runtime.agents,
        TaskEngineOptions(
            runtime.clock,
            interval=runtime.settings.task_interval_seconds,
            concurrency=runtime.settings.task_concurrency,
            backend_id=runtime.backend_id,
            node_concurrency=runtime.settings.task_node_concurrency,
            live_events=live_events,
        ),
        store=store,
    )


def _collector(runtime: WorkerRuntime, policy: FreshnessPolicy, engine: TaskEngine | None) -> Collector | None:
    """
    Build the collector, if the backend can call agents.

    :param runtime: shared worker resources.
    :param policy: the freshness thresholds.
    :param engine: optional task engine woken when scheduled jobs queue VM tasks.
    :return: The collector, if the backend can call agents.
    """
    if runtime.agents is None:
        return None

    hook_settings = CollectorHookSettings(
        PlacementPolicy(policy, runtime.settings.provision_requires_kvm),
        runtime.clock,
        timedelta(days=runtime.settings.event_retention_days),
        AlertDeliveryConfig.from_settings(runtime.settings),
    )
    hooks = CollectorHooks(runtime.database, runtime.agents, hook_settings, engine.wake if engine is not None else None)

    return Collector(
        runtime.database,
        runtime.agents,
        CollectorOptions(
            policy,
            runtime.clock,
            interval=runtime.settings.collector_interval_seconds,
            concurrency=runtime.settings.collector_concurrency,
            backend_id=runtime.backend_id,
        ),
        CollectorCallbacks(housekeeping=hooks.housekeeping_round, after_poll=hooks.after_poll_hooks),
    )


def _event_watcher(
    runtime: WorkerRuntime, live_events: LiveEventBus, collector: Collector | None
) -> HypervisorEventWatcher | None:
    """
    Build the hypervisor live event stream watcher, if agents are reachable.

    :param runtime: shared worker resources.
    :param live_events: fan-out bus to connected browsers.
    :param collector: collector triggered immediately on urgent domain events.
    :return: The hypervisor live event stream watcher, if agents are reachable.
    """
    if runtime.agents is None:
        return None

    return HypervisorEventWatcher(
        runtime.database,
        runtime.agents,
        live_events,
        EventWatcherOptions(refresher=collector, sync_interval=runtime.settings.task_interval_seconds),
    )


def _node_issuer(settings: BackendSettings, clock: Clock) -> NodeIssuer | None:
    """
    Load the issuer, if enrollment is configured.

    :param settings: the validated configuration.
    :param clock: the source of the current time.
    :return: The issuer, if enrollment is configured.
    """
    certificate, key = settings.node_issuer_cert, settings.node_issuer_key
    if certificate is None or key is None:
        return None

    return NodeIssuer.load(certificate, key, now=clock())


def _enrollment_pin(settings: BackendSettings) -> str | None:
    """
    Return the fingerprint agents must pin for the enrollment listener.

    :param settings: the validated configuration.
    :return: The fingerprint agents must pin for the enrollment listener.
    """
    if settings.enrollment_cert is None:
        return None

    certificate = x509.load_pem_x509_certificate(settings.enrollment_cert.read_bytes())
    return "sha256:" + certificate.fingerprint(hashes.SHA256()).hex()
