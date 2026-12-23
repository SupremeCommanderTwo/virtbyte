#!/usr/bin/env python3
"""
Boot a full live stack (PostgreSQL, built Next.js UI, mTLS backend, enrolled agent, real libvirtd)
and run Playwright ``e2e/live-stack.spec.ts`` against it.
"""

import asyncio
import os
import secrets
import shutil
import socket
import ssl
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypedDict
from uuid import UUID

import asyncpg
import dev_pki
import httpx
import uvicorn
from fastapi import FastAPI
from libvirt_lab import create_resources, lab_session

from virtbyte_agent.collectors.hypervisor import kvm_supported
from virtbyte_agent.security.state import load_identity
from virtbyte_agent.server import build_app as build_agent_app
from virtbyte_agent.services.enrollment import enroll
from virtbyte_agent.settings import AgentSettings
from virtbyte_backend.domain.clock import utc_now
from virtbyte_backend.main import create_app as create_backend_app
from virtbyte_backend.main import create_bootstrap_app
from virtbyte_backend.migrations import upgrade
from virtbyte_backend.models import DEFAULT_CLUSTER_ID
from virtbyte_backend.settings import BackendSettings

__all__ = ["main", "run_live_e2e"]

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_OUT = ROOT / "frontend" / "out"
DB_NAME: Final[str] = "virtbyte_live_e2e"


@dataclass(frozen=True, slots=True)
class LabPorts:
    """
    Loopback listener ports reserved for the live lab.
    """

    backend: int
    bootstrap: int
    agent: int


async def run_live_e2e() -> None:
    """
    Start PostgreSQL, ``libvirtd``, mTLS agent, and backend, then execute ``e2e/live-stack.spec.ts``.
    """
    libvirtd = shutil.which("libvirtd")
    if libvirtd is None or not FRONTEND_OUT.is_dir():
        raise SystemExit("Run `pnpm -C frontend build` and ensure libvirtd is installed first.")

    with tempfile.TemporaryDirectory(prefix="vb-live-", dir="/tmp") as short_dir:
        root = Path(short_dir)
        async with _postgres(root / "pg") as db_url:
            await _run_with_db(root, db_url, libvirtd)


def main() -> None:
    """
    Run the live full-stack Playwright E2E check.
    """
    try:
        asyncio.run(run_live_e2e())
    except KeyboardInterrupt:
        sys.exit(130)


def _free_port() -> int:
    """
    Find and return an unused loopback TCP port.

    :return: And return an unused loopback TCP port.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@asynccontextmanager
async def _postgres(root: Path) -> AsyncIterator[str]:
    """
    Start a temporary PostgreSQL instance under ``root`` and yield the migrated database URL.

    :param root: temporary workspace directory.
    :yields: The connection URL while the server is running.
    """
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if initdb is None or pg_ctl is None:
        raise SystemExit("PostgreSQL initdb and pg_ctl are required")

    data, sockets = root / "pg-data", root / "pg-sock"
    await asyncio.to_thread(sockets.mkdir, parents=True)
    init_proc = await asyncio.create_subprocess_exec(
        initdb,
        "-D",
        str(data),
        "-U",
        "postgres",
        "--auth=trust",
        "-E",
        "UTF8",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await init_proc.wait() != 0:
        raise RuntimeError("initdb failed")

    options = f"-c listen_addresses= -c unix_socket_directories={sockets} -c fsync=off"
    start_proc = await asyncio.create_subprocess_exec(
        pg_ctl,
        "-D",
        str(data),
        "-l",
        str(root / "pg.log"),
        "-o",
        options,
        "-w",
        "-s",
        "start",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await start_proc.wait() != 0:
        raise RuntimeError("pg_ctl start failed")

    url = f"postgresql+asyncpg://postgres@/{DB_NAME}?host={sockets}"
    try:
        conn = await asyncpg.connect(host=str(sockets), user="postgres", database="postgres")
        try:
            await conn.execute(f"CREATE DATABASE {DB_NAME}")
        finally:
            await conn.close()
        await upgrade(url)
        yield url
    finally:
        stop_proc = await asyncio.create_subprocess_exec(
            pg_ctl,
            "-D",
            str(data),
            "-m",
            "immediate",
            "-w",
            "-s",
            "stop",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await stop_proc.wait()


class TlsOptions(TypedDict, total=False):
    """
    TLS options passed to Uvicorn for the live test listeners.
    """

    ssl_certfile: str | Path | None
    ssl_keyfile: str | Path | None
    ssl_ca_certs: str | None
    ssl_cert_reqs: int


@asynccontextmanager
async def _serving(app: FastAPI, *, port: int, ssl_kwargs: TlsOptions | None = None) -> AsyncIterator[str]:
    """
    Serve an ASGI application with uvicorn on loopback and shut it down cleanly on exit.

    :param app: ASGI app instance with lifespan already entered.
    :param port: TCP port on ``127.0.0.1``.
    :param ssl_kwargs: optional TLS keyword arguments for ``uvicorn.Config``.
    :yields: The connection URL while the server is running.
    """
    kwargs: TlsOptions = ssl_kwargs or {}
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="off",
        timeout_graceful_shutdown=5,
        **kwargs,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(15):
            # layout-while: Poll the server startup flag until it is ready or the surrounding timeout fires.
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("server stopped before startup")
                await asyncio.sleep(0.02)

        scheme = "https" if ssl_kwargs else "http"
        yield f"{scheme}://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def _enroll_agent(bootstrap_url: str, backend_url: str, state_dir: Path) -> UUID:
    """
    Create an invitation via the live backend HTTP API and enroll the local agent.

    :param bootstrap_url: mTLS enrollment listener URL.
    :param backend_url: plain HTTP backend API URL.
    :param state_dir: directory for the agent's private identity files.
    """

    async with httpx.AsyncClient(base_url=backend_url) as client:
        response = await client.get("/auth/session")
        response.raise_for_status()
        session = response.json()
        headers = {"x-csrf-token": session["csrf_token"], "origin": backend_url}

        invite = await client.post(
            f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/enrollments",
            json={"name": "live-kvm", "kind": "local"},
            headers=headers,
        )
        invite.raise_for_status()
        payload = invite.json()

    outcome = await asyncio.to_thread(
        enroll,
        endpoint=bootstrap_url,
        pin=str(payload["server_pin"]),
        state_dir=state_dir,
        token=str(payload["token"]),
    )
    return UUID(outcome.node_id)


async def _run_with_db(root: Path, db_url: str, libvirtd: str) -> None:
    """
    Run ``libvirtd``, mTLS agent, backend, and Playwright against ``db_url``.

    :param root: short temporary workspace directory.
    :param db_url: migrated PostgreSQL database URL.
    :param libvirtd: path to ``libvirtd``.
    """
    pki, state_dir = root / "pki", root / "agent"
    dev_pki.generate(pki)
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit("pnpm is required")

    ports = LabPorts(_free_port(), _free_port(), _free_port())
    async with lab_session(root, libvirtd, 120) as client:
        pool, net = await create_resources(client, root / "pool", "images", "br-lo")
        kvm_ok = await kvm_supported(client)
        settings = _backend_settings(db_url, pki, kvm_ok, ports)
        agent_settings = _agent_settings(state_dir, ports.agent, kvm_ok, (UUID(str(pool.uuid)), UUID(str(net.uuid))))
        await _run_services(settings, agent_settings, pnpm)


def _backend_settings(db_url: str, pki: Path, kvm_ok: bool, ports: LabPorts) -> BackendSettings:
    """
    Configure the local control plane and enrollment listener.

    :param db_url: migrated database URL.
    :param pki: temporary PKI directory.
    :param kvm_ok: whether KVM is available.
    :param ports: local backend, enrollment and agent listener ports.
    """
    origin = f"http://127.0.0.1:{ports.backend}"
    return BackendSettings(
        database_url=db_url,
        auth_mode="local",
        public_origin=origin,
        http_port=ports.backend,
        enrollment_port=ports.bootstrap,
        frontend_dir=FRONTEND_OUT,
        csrf_secret=secrets.token_hex(32),
        collector_interval_seconds=1.0,
        task_interval_seconds=0.5,
        provision_requires_kvm=kvm_ok,
        node_issuer_cert=pki / "issuer.crt",
        node_issuer_key=pki / "issuer.key",
        agent_client_ca=pki / "ca.crt",
        enrollment_cert=pki / "enrollment.crt",
        enrollment_key=pki / "enrollment.key",
        node_ca=pki / "ca.crt",
        agent_client_cert=pki / "backend.crt",
        agent_client_key=pki / "backend.key",
        enrollment_local_url=f"https://127.0.0.1:{ports.bootstrap}",
        agent_local_url=f"https://127.0.0.1:{ports.agent}",
    )


def _agent_settings(state_dir: Path, port: int, kvm_ok: bool, resources: tuple[UUID, UUID]) -> AgentSettings:
    """
    Enable the lab agent's guest operations on the isolated pool and network.

    :param state_dir: temporary agent identity and state directory.
    :param port: agent listener port.
    :param kvm_ok: whether KVM is available.
    :param resources: approved storage pool and network UUIDs.
    """
    pool_id, network_id = resources
    return AgentSettings(
        libvirt_uri="qemu:///session",
        host="127.0.0.1",
        port=port,
        state_dir=state_dir,
        allow_vm_actions=True,
        allow_provisioning=True,
        allow_force_stop=True,
        allow_console=True,
        allow_snapshots=True,
        allow_vm_deletion=True,
        allow_retained_cleanup=True,
        require_kvm=kvm_ok,
        approved_storage_pools=[pool_id],
        approved_networks=[network_id],
    )


async def _run_services(settings: BackendSettings, agent_settings: AgentSettings, pnpm: str) -> None:
    """
    Serve the backend and enrolled host agent while running the browser test.

    :param settings: backend configuration.
    :param agent_settings: host agent configuration before enrollment.
    :param pnpm: package manager executable.
    """
    backend = create_backend_app(settings, clock=utc_now, collect=True)
    bootstrap = create_bootstrap_app(settings, clock=utc_now)
    async with AsyncExitStack() as stack:
        backend_url, bootstrap_url = await _serve_control_plane(stack, backend, bootstrap, settings)
        await _serve_agent(stack, bootstrap_url, backend_url, agent_settings)

        # Stop background clients and disconnect their streams before the listeners close.
        stack.callback(backend.state.live_events.close)
        if backend.state.agents is not None:
            stack.push_async_callback(backend.state.agents.aclose)

        for worker in (
            backend.state.image_worker,
            backend.state.engine,
            backend.state.event_watcher,
            backend.state.collector,
        ):
            if worker is not None:
                stack.push_async_callback(worker.stop)

        await backend.state.collector.poll_once()
        await _playwright(pnpm, backend_url)


async def _serve_control_plane(
    stack: AsyncExitStack, backend: FastAPI, bootstrap: FastAPI, settings: BackendSettings
) -> tuple[str, str]:
    """
    Start both control plane listeners under the caller's resource stack.

    :param stack: live service cleanup stack.
    :param backend: control plane application.
    :param bootstrap: enrollment application.
    :param settings: listener configuration.
    """
    await stack.enter_async_context(backend.router.lifespan_context(backend))
    await stack.enter_async_context(bootstrap.router.lifespan_context(bootstrap))

    backend_url = await stack.enter_async_context(_serving(backend, port=settings.http_port))
    bootstrap_url = await stack.enter_async_context(
        _serving(
            bootstrap,
            port=settings.enrollment_port,
            ssl_kwargs={"ssl_certfile": settings.enrollment_cert, "ssl_keyfile": settings.enrollment_key},
        )
    )

    return backend_url, bootstrap_url


async def _serve_agent(stack: AsyncExitStack, bootstrap_url: str, backend_url: str, settings: AgentSettings) -> None:
    """
    Enroll and serve an agent under the caller's resource stack.

    :param stack: live service cleanup stack.
    :param bootstrap_url: enrollment origin.
    :param backend_url: backend origin.
    :param settings: agent configuration before enrollment.
    """
    state_dir = settings.state_dir
    if state_dir is None:
        raise RuntimeError("agent state directory is required")

    node_id = await _enroll_agent(bootstrap_url, backend_url, state_dir)
    identity = load_identity(state_dir)
    if identity is None:
        raise RuntimeError("agent identity missing after enrollment")

    agent_app = build_agent_app(settings.model_copy(update={"node_id": node_id}))
    await stack.enter_async_context(agent_app.router.lifespan_context(agent_app))
    await stack.enter_async_context(
        _serving(
            agent_app,
            port=settings.port,
            ssl_kwargs={
                "ssl_certfile": identity.certificate,
                "ssl_keyfile": identity.key,
                "ssl_ca_certs": str(identity.client_ca),
                "ssl_cert_reqs": ssl.CERT_REQUIRED,
            },
        )
    )


async def _playwright(pnpm: str, backend_url: str) -> None:
    """
    Execute the live-stack Playwright scenario.

    :param pnpm: package manager executable.
    :param backend_url: running control plane origin.
    """
    pw_env = os.environ.copy()
    pw_env["VIRTBYTE_BASE_URL"] = backend_url

    pw_proc = await asyncio.create_subprocess_exec(
        pnpm,
        "-C",
        "frontend",
        "exec",
        "playwright",
        "test",
        "e2e/live-stack.spec.ts",
        cwd=ROOT,
        env=pw_env,
    )
    if await pw_proc.wait() != 0:
        raise RuntimeError("Playwright live-stack test failed")


if __name__ == "__main__":
    main()
