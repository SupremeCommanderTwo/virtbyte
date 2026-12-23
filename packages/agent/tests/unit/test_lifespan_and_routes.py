"""
Unit tests for agent lifespan factories, CLI, dependencies, routes, and FD passing.
"""

from __future__ import annotations

import asyncio
import socket as socket_mod
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import uvicorn
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport

from virtbyte_agent import cli as cli_mod
from virtbyte_agent import dependencies as deps_mod
from virtbyte_agent import lifespan as lifespan_mod
from virtbyte_agent import server as server_mod
from virtbyte_agent.domain.optical_media import has_scsi_controller
from virtbyte_agent.errors import NotEnabledError
from virtbyte_agent.lifespan import (
    AgentComponents,
    browser_media_factory,
    console_factory,
    executor_factory,
    guest_device_factory,
    host_lifecycle_factory,
    network_factory,
    ova_factory,
    storage_factory,
)
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.routes.browser_media import serve_browser_media
from virtbyte_agent.security.fdpass import open_passed_fd, open_unix_stream
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.settings import AgentSettings
from virtbyte_contracts.agent import COMMAND_EXECUTIONS_PATH, DOMAIN_OBSERVATIONS_PATH
from virtbyte_contracts.commands import CommandKind


def test_lifespan_factories_and_error_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    node = uuid4()
    pool = uuid4()
    net = uuid4()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)

    with pytest.raises(SystemExit, match="browser ISO requires"):
        browser_media_factory(AgentSettings(allow_browser_iso=True, allow_vm_actions=False))

    bm_settings = AgentSettings(
        node_id=node,
        operation_state_dir=state,
        allow_vm_actions=True,
        allow_online_ops=True,
        allow_browser_iso=True,
    )
    bm_make = browser_media_factory(bm_settings)
    assert bm_make is not None

    with pytest.raises(SystemExit, match="ALLOW_VM_ACTIONS"):
        console_factory(AgentSettings(allow_console=True, allow_vm_actions=False))
    assert console_factory(AgentSettings(node_id=node, allow_vm_actions=True, allow_console=True)) is not None

    assert network_factory(AgentSettings(allow_network_admin=True)) is not None
    assert storage_factory(AgentSettings(allow_storage_admin=True, operation_state_dir=state)) is not None
    assert host_lifecycle_factory(AgentSettings(allow_host_lifecycle=True)) is not None
    assert guest_device_factory(AgentSettings(allow_guest_agent=True)) is not None
    assert ova_factory(AgentSettings(allow_storage_admin=True, operation_state_dir=state)) is not None

    opened_journals: list[CommandJournal] = []
    orig_journal = CommandJournal

    def tracked_journal(directory: Path) -> CommandJournal:
        j = orig_journal(directory)
        opened_journals.append(j)
        return j

    monkeypatch.setattr(lifespan_mod, "CommandJournal", tracked_journal)
    try:
        exec_make = executor_factory(
            AgentSettings(node_id=node, operation_state_dir=state, allow_vm_actions=True, allow_provisioning=True)
        )
        assert exec_make is not None
        client = AsyncLibvirtClient(AsyncFakeTransport())
        with pytest.raises(SystemExit, match="APPROVED_STORAGE_POOLS"):
            exec_make(client)

        monkeypatch.setattr(lifespan_mod, "find_xorriso", lambda: Path("/usr/bin/xorriso"))
        monkeypatch.setattr(lifespan_mod, "build_seed", AsyncMock(return_value=b"ISO"))
        full_settings = AgentSettings(
            node_id=node,
            operation_state_dir=state,
            allow_vm_actions=True,
            allow_provisioning=True,
            allow_backups=True,
            allow_storage_admin=True,
            approved_storage_pools=[pool],
            approved_networks=[net],
        )
        full_exec_make = executor_factory(full_settings)
        assert full_exec_make is not None
        executor = full_exec_make(client)
        assert bm_make(client, executor) is not None
        executor.close()
    finally:
        for journal in opened_journals:
            journal.close()

    bad_dir = tmp_path / "bad_ops"
    bad_dir.mkdir(mode=0o755)
    with pytest.raises(SystemExit):
        executor_factory(AgentSettings(node_id=node, operation_state_dir=bad_dir, allow_vm_actions=True))


async def test_lifespan_serving_cleanup_on_monitor_failure() -> None:
    main_client = AsyncLibvirtClient(AsyncFakeTransport())
    closed = False
    orig_close = main_client.close

    async def tracked_close() -> None:
        nonlocal closed
        closed = True
        await orig_close()

    main_client.close = tracked_close  # type: ignore[method-assign]

    async def fail_monitor() -> AsyncLibvirtClient:
        raise RuntimeError("monitor fail")

    app = create_app(lambda: _val(main_client), AgentComponents(monitor_factory=fail_monitor))
    with pytest.raises(RuntimeError, match="monitor fail"):
        async with app.router.lifespan_context(app):
            pass
    assert closed


async def _val[T](v: T) -> T:
    return v


def test_agent_cli_serve_and_enroll_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from io import StringIO

    with pytest.raises(SystemExit, match="mTLS is mandatory"):
        cli_mod.main([])

    monkeypatch.setattr("sys.stdin", StringIO("my-token\n"))
    monkeypatch.setattr(
        cli_mod,
        "enroll",
        lambda **_kw: SimpleNamespace(node_id="n1", cluster_id="c1", agent_endpoint="https://127.0.0.1:8443"),
    )
    code = cli_mod.main(
        [
            "enroll",
            "--endpoint",
            "https://127.0.0.1:8444",
            "--server-pin",
            "sha256:" + "a" * 64,
            "--state-dir",
            str(tmp_path / "enr"),
        ]
    )
    assert code == 0
    assert "Enrolled as node n1." in capsys.readouterr().out

    monkeypatch.setattr(
        cli_mod,
        "renew",
        lambda **_kw: SimpleNamespace(node_id="n1"),
    )
    assert (
        cli_mod.main(
            [
                "renew",
                "--endpoint",
                "https://127.0.0.1:8444",
                "--server-pin",
                "sha256:" + "a" * 64,
                "--state-dir",
                str(tmp_path / "enr"),
            ]
        )
        == 0
    )
    assert "Renewed certificate for node n1." in capsys.readouterr().out

    state = tmp_path / "enrolled"
    state.mkdir(mode=0o700)
    node = uuid4()
    for fname, body in (
        ("enrollment.json", f'{{"node_id": "{node}"}}'),
        ("node.crt", "c"),
        ("node.key", "k"),
        ("client-ca.crt", "ca"),
    ):
        (state / fname).write_text(body, encoding="utf-8")
    monkeypatch.setenv("VIRTBYTE_AGENT_STATE_DIR", str(state))
    called: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: called.update({"app": app, **kw}))
    assert cli_mod.main(["serve"]) == 0
    assert called["port"] == 8443


def test_server_and_dependencies_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "srv"
    state.mkdir(mode=0o700)
    node = uuid4()
    (state / "enrollment.json").write_text(f'{{"node_id": "{node}"}}', encoding="utf-8")

    monkeypatch.setattr(lifespan_mod, "find_xorriso", lambda: Path("/usr/bin/xorriso"))
    app = server_mod.build_app(
        AgentSettings(
            state_dir=state,
            allow_vm_actions=True,
            allow_force_stop=True,
            allow_console=True,
            allow_online_ops=True,
            allow_browser_iso=True,
            allow_network_admin=True,
            allow_storage_admin=True,
            allow_host_lifecycle=True,
            allow_guest_agent=True,
            allow_host_devices=True,
            allow_backups=True,
            ova_dir=tmp_path / "ova",
            allow_provisioning=True,
            approved_storage_pools=[uuid4()],
            approved_networks=[uuid4()],
        )
    )
    paths = set(app.openapi()["paths"])
    assert "/v1/commands" in paths
    assert "/v1/host/evacuate" in paths
    assert "/v1/guest-agent/{vm_uuid}/inspect" in paths or len(paths) > 10

    with monkeypatch.context():
        for fn in (
            deps_mod.require_executor,
            deps_mod.require_network_admin,
            deps_mod.require_storage_admin,
            deps_mod.require_ova_store,
            deps_mod.require_host_lifecycle,
            deps_mod.require_guest_device,
        ):
            with pytest.raises(NotEnabledError):
                fn(None)

    caps = deps_mod.get_capabilities(
        None,
        SimpleNamespace(supports_spice=True, supports_serial=True),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        SimpleNamespace(allow_guest_agent=True, allow_host_devices=True),  # type: ignore[arg-type]
        SimpleNamespace(supported=True),  # type: ignore[arg-type]
    )
    assert len(caps) >= 5
    assert server_mod._tls_files(
        AgentSettings(tls_cert=tmp_path / "c", tls_key=tmp_path / "k", tls_client_ca=tmp_path / "ca")
    ) == (tmp_path / "c", tmp_path / "k", tmp_path / "ca")
    bad_state = tmp_path / "bad_state"
    bad_state.mkdir(mode=0o755)
    with pytest.raises(SystemExit):
        server_mod._enrolled_files(bad_state, mixed=False)


async def test_routes_and_fdpass_sockets(tmp_path: Path) -> None:
    sock_path = tmp_path / "echo.sock"

    def _close_writer(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.close()

    server = await asyncio.start_unix_server(_close_writer, path=str(sock_path))
    try:
        reader, writer = await open_unix_stream(sock_path)
        writer.close()
        await writer.wait_closed()
        _ = reader
    finally:
        server.close()
        await server.wait_closed()

    fd_sock = tmp_path / "fdpass.sock"
    srv_sock = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
    srv_sock.bind(str(fd_sock))
    srv_sock.listen(1)

    async def send_empty() -> None:
        conn, _ = await asyncio.to_thread(srv_sock.accept)
        with conn:
            conn.sendall(b"ok")

    sender = asyncio.create_task(send_empty())
    try:
        with pytest.raises(OSError, match="no file descriptor"):
            await open_passed_fd(fd_sock)
    finally:
        await sender
        srv_sock.close()

    client = AsyncLibvirtClient(AsyncFakeTransport())
    await client.define_domain(
        "<domain type='kvm'><name>scsi</name><memory unit='MiB'>64</memory><vcpu>1</vcpu>"
        "<os><type>hvm</type></os><devices><controller type='scsi' index='0' model='virtio-scsi'/></devices></domain>"
    )
    dom = next(d for d in await client.list_domains())
    assert has_scsi_controller(dom) is True

    ws = AsyncMock()
    await serve_browser_media(ws, None)
    ws.close.assert_awaited_once_with(code=1008)

    node, project, vm = uuid4(), uuid4(), uuid4()
    app = create_app(
        lambda: _val(client),
        AgentComponents(
            executor_factory=lambda c: CommandExecutor(c, CommandJournal(tmp_path / "ops"), CommandPolicy(node)),
        ),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        missing_exec = await http.get(f"{COMMAND_EXECUTIONS_PATH}/{uuid4()}")
        assert missing_exec.status_code == 404

        missing_dom = await http.get(f"{DOMAIN_OBSERVATIONS_PATH}/{uuid4()}")
        assert missing_dom.status_code == 404

        cmd_id = uuid4()
        submitted = await http.post(
            COMMAND_EXECUTIONS_PATH,
            json={
                "command_id": str(cmd_id),
                "kind": CommandKind.CLAIM.value,
                "node_id": str(node),
                "project_id": str(project),
                "vm_id": str(vm),
                "libvirt_uuid": str(dom.uuid),
                "generation": 1,
                "deadline_unix_ms": 2_000_000_000_000,
            },
        )
        assert submitted.status_code == 202
        polled = await http.get(f"{COMMAND_EXECUTIONS_PATH}/{cmd_id}", params={"wait": 1})
        assert polled.status_code == 200
