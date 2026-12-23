"""
Test harness: a running backend in OIDC mode wired to the fake provider.
"""

import inspect
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fake_provider import CLIENT_ID, ISSUER, FakeProvider
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.console_access import ConsoleWorker
from virtbyte_backend.main import create_app
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.compute.operator_tasks import OperatorTaskCoordinator
from virtbyte_backend.services.console import ConsoleService
from virtbyte_backend.services.enrollment import EnrollmentService
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.services.images import ImageService
from virtbyte_backend.services.inventory import InventoryService
from virtbyte_backend.services.nodes import NodeService
from virtbyte_backend.settings import BackendSettings

ORIGIN = "http://localhost:8000"


class FakeClock:
    """
    A clock tests move by hand.
    """

    def __init__(self) -> None:
        self.current = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        """
        Move the clock forward.

        :param delta: how far.
        """
        self.current += delta


class Transactional:
    """
    A service whose coroutine methods each run in a transaction of their own.
    """

    def __init__(self, database: Database, build: Callable[[AsyncSession], object]) -> None:
        """
        Wrap a service.

        :param database: opens the transactions.
        :param build: creates the service over a session.
        """
        self._database = database
        self._build = build

    def __getattr__(self, name: str) -> Any:
        """
        Return a method that runs in its own transaction, or a plain attribute.

        :param name: the attribute.
        """
        service = self._build(self._database.session())
        if not inspect.iscoroutinefunction(getattr(type(service), name, None)):
            return getattr(service, name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            async with self._database.transaction() as session:
                return await getattr(self._build(session), name)(*args, **kwargs)

        return call


class Services:
    """
    Shortcuts from tests to the running backend's shared objects and services.
    """

    def __init__(self, app: FastAPI) -> None:
        """
        Read the application's state.

        :param app: the started application.
        """
        self.state = app.state

    def __getattr__(self, name: str) -> Any:
        """
        Return a shared object of ``app.state``.

        :param name: its name.
        """
        return getattr(self.state, name)

    def _service(self, build: Callable[[AsyncSession], object]) -> Any:
        """
        Wrap a service built over its own transactions.

        :param build: creates the service over a session.
        """
        return Transactional(self.state.database, build)

    @property
    def nodes(self) -> Any:
        """
        The node service.
        """
        return self._service(lambda session: NodeService(session, self.state.policy, self.state.clock))

    @property
    def identity(self) -> Any:
        """
        The identity service.
        """
        return self._service(lambda session: IdentityService(session, clock=self.state.clock))

    @property
    def inventory(self) -> Any:
        """
        The inventory service.
        """
        return self._service(lambda session: InventoryService(session, self.state.policy, self.state.clock))

    @property
    def images(self) -> Any:
        """
        The image service.
        """
        return self._service(lambda session: ImageService(session, self.state.image_store, self.state.clock))

    @property
    def compute(self) -> Any:
        """
        The compute service.
        """
        return self._service(
            lambda session: ComputeService(
                session,
                Admission(session, self.state.policy, self.state.clock),
                self.state.policy,
                self.state.clock,
            )
        )

    @property
    def recovery(self) -> Any:
        """
        Held task recovery.
        """
        return self._service(
            lambda session: OperatorTaskCoordinator(
                session,
                Admission(session, self.state.policy, self.state.clock),
                self.state.clock,
            )
        )

    @property
    def enrollment(self) -> Any:
        """
        The enrollment service.
        """
        return self._service(
            lambda session: EnrollmentService(session, self.state.issuer, self.state.policy, self.state.clock)
        )

    @property
    def console(self) -> Any:
        """
        The console service.
        """
        return self._service(
            lambda session: ConsoleService(
                session,
                Admission(session, self.state.policy, self.state.clock),
                ConsoleWorker(self.state.clock, self.state.backend_id),
            )
        )


@dataclass
class Backend:
    """
    A started backend and what tests need to drive it.
    """

    app: FastAPI
    provider: FakeProvider
    clock: FakeClock

    @property
    def services(self) -> Services:
        """
        The running services.
        """
        return Services(self.app)

    def browser(self) -> httpx.AsyncClient:
        """
        Return a new browser: an HTTP client with its own cookie jar.
        """
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN)

    async def sign_in(
        self,
        browser: httpx.AsyncClient,
        *,
        subject: str = "alice",
        name: str = "Alice",
        sign_with_other_key: bool = False,
        overrides: dict[str, object] | None = None,
    ) -> httpx.Response:
        """
        Run the whole sign-in and return the callback's response.

        :param browser: the browser that signs in.
        :param subject: the user's ``sub``.
        :param name: the user's display name.
        :param sign_with_other_key: sign with a key the provider does not publish.
        :param overrides: ID token claims that replace the valid ones.
        """
        login = await browser.get("/auth/login")
        callback = self.provider.approve(
            login.headers["location"],
            subject=subject,
            name=name,
            sign_with_other_key=sign_with_other_key,
            overrides=overrides,
        )
        return await browser.get(callback.removeprefix(ORIGIN))


def oidc_settings(database_url: str) -> BackendSettings:
    """
    Return settings for the OIDC mode against the fake provider.

    :param database_url: the test database.
    """
    return BackendSettings(
        database_url=database_url,
        auth_mode="oidc",
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT_ID,
        public_origin=ORIGIN,
        csrf_secret="test-secret",
    )


@asynccontextmanager
async def running_backend(settings: BackendSettings, provider: FakeProvider | None = None) -> AsyncIterator[Backend]:
    """
    Start the application with a fake provider and a movable clock.

    :param settings: the backend configuration.
    :param provider: the fake provider to use; a fresh one by default.
    """
    provider = provider or FakeProvider()
    clock = FakeClock()
    app = create_app(settings, oidc_transport=provider.transport(), clock=clock)
    async with app.router.lifespan_context(app):
        yield Backend(app, provider, clock)


def local_settings(database_url: str, **overrides: object) -> BackendSettings:
    """
    Return settings for the local operator mode.

    :param database_url: the test database.
    :param overrides: settings to change.
    """
    return BackendSettings.model_validate({"database_url": database_url, "csrf_secret": "test-secret", **overrides})


@asynccontextmanager
async def running_local_backend(
    settings: BackendSettings, clock: FakeClock | None = None
) -> AsyncIterator[LocalBackend]:
    """
    Start the browser application in local mode, without the background collector.

    :param settings: the backend configuration.
    :param clock: the clock to use; a fresh movable one by default.
    """
    clock = clock or FakeClock()
    app = create_app(settings, clock=clock, collect=False)
    async with app.router.lifespan_context(app):
        browser = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"host": "localhost:8000"}
        )
        try:
            yield LocalBackend(app, clock, browser)
        finally:
            await browser.aclose()


@dataclass
class LocalBackend:
    """
    A started local-mode backend and an authenticated browser.
    """

    app: FastAPI
    clock: FakeClock
    browser: httpx.AsyncClient
    _token: str | None = None

    @property
    def services(self) -> Services:
        """
        The running services.
        """
        return Services(self.app)

    async def post(
        self, path: str, json: object | None = None, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        """
        POST with the CSRF proof of the local operator.

        :param path: the request path.
        :param json: the JSON body.
        :param headers: further request headers, such as ``Idempotency-Key``.
        """
        if self._token is None:
            session = (await self.browser.get("/auth/session")).json()
            self._token = session["csrf_token"]
        proof = {"x-csrf-token": self._token or "", "origin": ORIGIN}
        return await self.browser.post(path, json=json, headers=proof | (headers or {}))
