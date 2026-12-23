"""
Unit coverage for local lab, discovery, and bootstrap developer tools.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import types
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import asyncpg
import ceph_lab
import cloud_init_lab
import dev_discovery
import dev_fixtures
import httpx
import libvirt_lab
import live_browser_e2e
import pytest
import uvicorn
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_contracts.commands import CommandOutcome, CommandResponse


@dataclass
class _StubResource:
    uuid: str


class _FakeDiscoveryClient:
    def __init__(self, *, active_pools: bool = True, active_nets: bool = True, fail_inspect: bool = False) -> None:
        self.active_pools = active_pools
        self.active_nets = active_nets
        self.fail_inspect = fail_inspect
        self.closed = False

    async def list_pools(self) -> list[_StubResource]:
        if self.fail_inspect:
            raise TimeoutError("timed out")
        return [_StubResource("pool-b"), _StubResource("pool-a")]

    async def get_pool_info(self, pool: _StubResource) -> SimpleNamespace:
        state = 2 if (self.active_pools and pool.uuid == "pool-a") else 0
        return SimpleNamespace(state=state)

    async def list_networks(self) -> list[_StubResource]:
        return [_StubResource("net-b"), _StubResource("net-a")]

    async def is_network_active(self, net: _StubResource) -> bool:
        return self.active_nets and net.uuid == "net-a"

    async def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self, returncode: int = 0, *, timeout_on_wait: bool = False) -> None:
        self._returncode = returncode
        self._timeout_on_wait = timeout_on_wait
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        if self._timeout_on_wait and not self.killed:
            self._timeout_on_wait = False
            raise TimeoutError("hang")
        return self._returncode


def test_ceph_lab_probe_and_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="fsid-123\n"),
    )
    ceph_lab.main()
    out = capsys.readouterr().out
    assert "fsid-123" in out
    assert "Slice 15" in out

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: object())
    ceph_lab.main()
    assert ceph_lab.probe_ceph_support()["cluster_fsid"] is None


async def test_dev_discovery_handles_errors_active_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail_open(_uri: str, *, reconnect: bool) -> object:
        _ = reconnect
        raise OSError("no daemon")

    monkeypatch.setattr(AsyncLibvirtClient, "open", staticmethod(fail_open))
    assert (
        await dev_discovery.discover_libvirt_ide_env(env_path=tmp_path / "a.env", libvirt_uri="qemu:///session") is None
    )

    inspect_fail_client = _FakeDiscoveryClient(fail_inspect=True)

    async def open_fail_inspect(_uri: str, *, reconnect: bool) -> _FakeDiscoveryClient:
        _ = reconnect
        return inspect_fail_client

    monkeypatch.setattr(AsyncLibvirtClient, "open", staticmethod(open_fail_inspect))
    assert (
        await dev_discovery.discover_libvirt_ide_env(env_path=tmp_path / "b.env", libvirt_uri="qemu:///session") is None
    )
    assert inspect_fail_client.closed

    active_client = _FakeDiscoveryClient(active_pools=True, active_nets=True)

    async def open_active(_u: str, *, reconnect: bool) -> _FakeDiscoveryClient:
        _ = reconnect
        return active_client

    monkeypatch.setattr(AsyncLibvirtClient, "open", staticmethod(open_active))
    env_file = tmp_path / "sub" / "ide.env"
    result = await dev_discovery.discover_libvirt_ide_env(env_path=env_file, libvirt_uri="qemu:///session")
    assert result == (["pool-a"], ["net-a"])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert "VIRTBYTE_AGENT_ALLOW_PROVISIONING=true" in env_file.read_text(encoding="utf-8")

    fallback_client = _FakeDiscoveryClient(active_pools=False, active_nets=False)

    async def open_fallback(_u: str, *, reconnect: bool) -> _FakeDiscoveryClient:
        _ = reconnect
        return fallback_client

    monkeypatch.setattr(AsyncLibvirtClient, "open", staticmethod(open_fallback))
    fallback = await dev_discovery.discover_libvirt_ide_env(env_path=env_file, libvirt_uri="qemu:///session")
    assert fallback == (["pool-a", "pool-b"], ["net-a", "net-b"])

    dev_discovery._write_ide_env(env_path=env_file, libvirt_uri="qemu:///session", pool_uuids=[], network_uuids=[])
    text = env_file.read_text(encoding="utf-8")
    assert "VIRTBYTE_AGENT_ALLOW_PROVISIONING=false" in text
    assert "APPROVED_" not in text


def test_dev_fixtures_main_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[dict[str, object]] = []

    async def fake_seed(**kwargs: object) -> None:
        seen.append(kwargs)

    async def fake_discover(*, env_path: Path, libvirt_uri: str) -> tuple[list[str], list[str]]:
        _ = (env_path, libvirt_uri)
        return (["p1"], ["n1"])

    monkeypatch.setattr(dev_fixtures, "seed_database", fake_seed)
    monkeypatch.setattr(dev_fixtures, "discover_libvirt_ide_env", fake_discover)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dev_fixtures.py",
            "--pki-dir",
            str(tmp_path / "pki"),
            "--agent-state-dir",
            str(tmp_path / "agent"),
            "--ide-env-file",
            str(tmp_path / "ide.env"),
            "--node-name",
            "dev-box",
        ],
    )
    assert dev_fixtures.main() == 0
    assert "1 pool(s) and 1 network(s)" in capsys.readouterr().out
    assert seen[0]["node_name"] == "dev-box"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dev_fixtures.py",
            "--pki-dir",
            str(tmp_path / "pki"),
            "--agent-state-dir",
            str(tmp_path / "agent"),
            "--skip-libvirt-discovery",
        ],
    )
    assert dev_fixtures.main() == 0


async def test_libvirt_lab_session_resources_and_timeouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    domains = [_StubResource(str(uuid4()))]
    defined: list[object] = []

    class FakeClient:
        async def list_domains(self) -> list[_StubResource]:
            return domains

        async def undefine_domain(self, domain: _StubResource) -> None:
            defined.append(("undefine", domain.uuid))

        async def define_pool(self, pool: object) -> _StubResource:
            defined.append(pool)
            return _StubResource(str(uuid4()))

        async def start_pool(self, pool: _StubResource) -> None:
            defined.append(("start_pool", pool.uuid))

        async def define_network(self, net: object) -> _StubResource:
            defined.append(net)
            return _StubResource(str(uuid4()))

        async def start_network(self, net: _StubResource) -> None:
            defined.append(("start_net", net.uuid))

        async def close(self) -> None:
            defined.append("closed")

    proc = _FakeProcess(timeout_on_wait=True)

    async def fake_exec(*_args: object, **kwargs: object) -> _FakeProcess:
        env = kwargs["env"]
        assert isinstance(env, dict)
        xdg_run = Path(str(env["XDG_RUNTIME_DIR"]))
        sock_dir = xdg_run / "libvirt"
        await asyncio.to_thread(sock_dir.mkdir, parents=True)
        await asyncio.to_thread((sock_dir / "libvirt-sock").touch)
        return proc

    async def open_fake_client(_u: str, *, reconnect: bool) -> FakeClient:
        _ = reconnect
        return FakeClient()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(AsyncLibvirtClient, "open", staticmethod(open_fake_client))

    previous = os.environ.get("XDG_RUNTIME_DIR")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/tmp/orig-xdg")
    sess_root = tmp_path / "sess"
    sess_root.mkdir()
    async with libvirt_lab.lab_session(sess_root, "/usr/sbin/libvirtd", 30) as client:
        pool, net = await libvirt_lab.create_resources(client, tmp_path / "pool", "p", "n")
        assert pool.uuid
        assert net.uuid

    assert os.environ["XDG_RUNTIME_DIR"] == "/tmp/orig-xdg"
    assert proc.terminated and proc.killed
    assert ("undefine", domains[0].uuid) in defined
    assert "closed" in defined

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    async with AsyncExitStack() as stack:
        libvirt_lab._set_runtime_dir(stack, tmp_path)
        assert os.environ["XDG_RUNTIME_DIR"] == str(tmp_path)
    assert "XDG_RUNTIME_DIR" not in os.environ
    _ = previous

    import time as _time

    base = _time.monotonic()
    ticks = iter([base, base, base + 100.0])
    with monkeypatch.context() as scoped:
        scoped.setattr(_time, "monotonic", lambda: next(ticks, _time.monotonic_ns() / 1e9))
        with pytest.raises(TimeoutError, match="libvirtd did not create"):
            await libvirt_lab._wait_for_socket(tmp_path / "missing-sock")


async def _val[T](item: T) -> T:
    return item


async def test_cloud_init_lab_paths(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(cloud_init_lab, "find_xorriso", lambda: None)
    with pytest.raises(SystemExit, match="requires both"):
        await cloud_init_lab.run_lab()

    seed_bytes = b"ISO9660-SEED"
    calls: list[int] = []

    async def fake_build_seed(_xorriso: Path, _vm_id: UUID, _spec: object) -> bytes:
        calls.append(1)
        return seed_bytes if len(calls) <= 3 else b"DIFFERENT"

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cloud_init_lab, "find_xorriso", lambda: Path("/usr/bin/xorriso"))
    monkeypatch.setattr(cloud_init_lab, "build_seed", fake_build_seed)

    async def fail_provision(_tmp: Path, _lib: str, _xor: Path, _fix: object) -> None:
        return None

    monkeypatch.setattr(cloud_init_lab, "_provision_lab", fail_provision)
    await cloud_init_lab.run_lab()
    assert "PASS: cloud-init lab verified" in capsys.readouterr().out

    with pytest.raises(RuntimeError, match="not deterministic"):
        await cloud_init_lab.run_lab()


async def test_cloud_init_lab_helpers_and_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_content = b"QCOW2DATA"

    async def fake_exec(*args: object, **_kwargs: object) -> _FakeProcess:
        await asyncio.to_thread(Path(str(args[-2])).write_bytes, sample_content)
        return _FakeProcess(0)

    cache = ImageCache(tmp_path / "imgs")
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    with pytest.raises(SystemExit, match="requires qemu-img"):
        await cloud_init_lab._prepare_tiny_image(cache, tmp_path)

    monkeypatch.setattr(shutil, "which", lambda _n: "/usr/bin/qemu-img")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: _val(_FakeProcess(1)))
    with pytest.raises(RuntimeError, match="qemu-img create failed"):
        await cloud_init_lab._prepare_tiny_image(cache, tmp_path)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    img_src = await cloud_init_lab._prepare_tiny_image(cache, tmp_path)
    assert img_src.sha256 == hashlib.sha256(sample_content).hexdigest()

    pool_id, net_id = uuid4(), uuid4()
    fix = cloud_init_lab.SeedFixture(uuid4(), cloud_init_lab._cloud_init_spec(), b"SEED")

    class _FakeSess:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    async def fake_create(_client: object, pool_dir: Path, _pn: str, _nn: str) -> tuple[_StubResource, _StubResource]:
        await asyncio.to_thread(pool_dir.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((pool_dir / f"virtbyte-{fix.vm_id}-seed.iso").write_bytes, b"SEED")
        return _StubResource(str(pool_id)), _StubResource(str(net_id))

    async def fake_replay(_client: object, _lab: object, req: object) -> None:
        _ = req

    monkeypatch.setattr(cloud_init_lab, "lab_session", lambda *_a: _FakeSess())
    monkeypatch.setattr(cloud_init_lab, "create_resources", fake_create)
    with monkeypatch.context() as scoped:
        scoped.setattr(cloud_init_lab, "_replay_provision", fake_replay)
        await cloud_init_lab._provision_lab(tmp_path / "lab1", "/usr/sbin/libvirtd", Path("/usr/bin/xorriso"), fix)

        fix_bad = cloud_init_lab.SeedFixture(fix.vm_id, fix.cloud_init, b"MISMATCH")
        with pytest.raises(RuntimeError, match="differs from deterministic"):
            await cloud_init_lab._provision_lab(
                tmp_path / "lab2", "/usr/sbin/libvirtd", Path("/usr/bin/xorriso"), fix_bad
            )

    bad_req = cloud_init_lab._lab_request(fix, img_src, pool_id, net_id).model_copy(update={"provision": None})
    with pytest.raises(ValueError, match="missing provisioning"):
        await cloud_init_lab._replay_provision(
            types.SimpleNamespace(),  # type: ignore[arg-type]
            cloud_init_lab.ProvisionLab(tmp_path, cache, Path("/bin/true")),
            bad_req,
        )

    good_req = cloud_init_lab._lab_request(fix, img_src, pool_id, net_id)

    class _FakeProv:
        def __init__(self, _c: object, _p: object, _a: object, *, journal: object) -> None:
            _ = journal
            self.outcomes = [
                CommandResponse(command_id=good_req.command_id, outcome=CommandOutcome.SUCCEEDED, stage="done"),
                CommandResponse(command_id=good_req.command_id, outcome=CommandOutcome.SUCCEEDED, stage="done"),
            ]

        async def provision(self, _r: object) -> CommandResponse:
            return self.outcomes.pop(0)

    monkeypatch.setattr(cloud_init_lab, "kvm_supported", lambda _c: _val(False))
    monkeypatch.setattr(cloud_init_lab, "build_seed", lambda *_a: _val(b"SEED"))
    monkeypatch.setattr(cloud_init_lab, "Provisioner", _FakeProv)
    await cloud_init_lab._replay_provision(
        types.SimpleNamespace(),  # type: ignore[arg-type]
        cloud_init_lab.ProvisionLab(tmp_path / "r1", cache, Path("/bin/true")),
        good_req,
    )

    async def fail_provision(_self: object, _r: object) -> CommandResponse:
        return CommandResponse(
            command_id=good_req.command_id, outcome=CommandOutcome.FAILED, stage="error", message="boom"
        )

    monkeypatch.setattr(_FakeProv, "provision", fail_provision)
    with pytest.raises(RuntimeError, match="provision failed"):
        await cloud_init_lab._replay_provision(
            types.SimpleNamespace(),  # type: ignore[arg-type]
            cloud_init_lab.ProvisionLab(tmp_path / "r2", cache, Path("/bin/true")),
            good_req,
        )


def test_lab_sync_main_entrypoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cloud_init_lab, "run_lab", lambda: _val(None))
    cloud_init_lab.main()

    monkeypatch.setattr(live_browser_e2e, "run_live_e2e", lambda: _val(None))
    live_browser_e2e.main()

    def raise_interrupt(coro: object) -> object:
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        raise KeyboardInterrupt

    monkeypatch.setattr(asyncio, "run", raise_interrupt)
    with pytest.raises(SystemExit) as exc:
        live_browser_e2e.main()
    assert exc.value.code == 130


async def test_live_browser_e2e_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = tmp_path
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    with pytest.raises(SystemExit, match="frontend build"):
        await live_browser_e2e.run_live_e2e()

    assert live_browser_e2e._free_port() > 0

    class _FakeServer:
        def __init__(self, _cfg: object) -> None:
            self.started = True
            self.should_exit = False

        async def serve(self) -> None:
            return None

    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    async with live_browser_e2e._serving(SimpleNamespace(), port=8000) as url:  # type: ignore[arg-type]
        assert url == "http://127.0.0.1:8000"

    class _EarlyStopServer(_FakeServer):
        def __init__(self, cfg: object) -> None:
            super().__init__(cfg)
            self.started = False

    monkeypatch.setattr(uvicorn, "Server", _EarlyStopServer)
    with pytest.raises(RuntimeError, match="server stopped before startup"):
        async with live_browser_e2e._serving(SimpleNamespace(), port=8001):  # type: ignore[arg-type]
            pass


async def test_live_browser_e2e_postgres_enroll_and_services(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    with pytest.raises(SystemExit, match="initdb and pg_ctl"):
        async with live_browser_e2e._postgres(tmp_path / "pg-missing"):
            pass

    monkeypatch.setattr(shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: _val(_FakeProcess(0)))

    class _Conn:
        async def execute(self, _sql: str) -> None:
            return None

        async def close(self) -> None:
            return None

    monkeypatch.setattr(asyncpg, "connect", lambda **_kw: _val(_Conn()))
    monkeypatch.setattr(live_browser_e2e, "upgrade", lambda _url: _val(None))

    async with live_browser_e2e._postgres(tmp_path / "pg-ok") as db_url:
        assert "virtbyte_live_e2e" in db_url

    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: _val(_FakeProcess(1)))
    with pytest.raises(RuntimeError, match="initdb failed"):
        async with live_browser_e2e._postgres(tmp_path / "pg-fail"):
            pass

    node_id = uuid4()

    class _Resp:
        def __init__(self, data: object) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> object:
            return self._data

    class _HttpClient:
        def __init__(self, **_kw: object) -> None:
            pass

        async def __aenter__(self) -> _HttpClient:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        async def get(self, _path: str) -> _Resp:
            return _Resp({"csrf_token": "tok"})

        async def post(self, _path: str, **_kw: object) -> _Resp:
            return _Resp({"server_pin": "pin", "token": "inv"})

    monkeypatch.setattr(httpx, "AsyncClient", _HttpClient)
    monkeypatch.setattr(live_browser_e2e, "enroll", lambda **_kw: SimpleNamespace(node_id=str(node_id)))
    assert await live_browser_e2e._enroll_agent("https://127.0.0.1:8444", "http://127.0.0.1:8000", tmp_path) == node_id

    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: _val(_FakeProcess(0)))
    await live_browser_e2e._playwright("/usr/bin/pnpm", "http://127.0.0.1:8000")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *_a, **_kw: _val(_FakeProcess(1)))
    with pytest.raises(RuntimeError, match="Playwright live-stack test failed"):
        await live_browser_e2e._playwright("/usr/bin/pnpm", "http://127.0.0.1:8000")


async def test_live_browser_e2e_service_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    frontend_out = tmp_path / "out"
    frontend_out.mkdir()
    monkeypatch.setattr(live_browser_e2e, "FRONTEND_OUT", frontend_out)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    class _Ctx:
        def __init__(self, value: object = None) -> None:
            self.value = value

        async def __aenter__(self) -> object:
            return self.value

        async def __aexit__(self, *_a: object) -> None:
            return None

    with monkeypatch.context() as scoped:
        scoped.setattr(live_browser_e2e, "_postgres", lambda _p: _Ctx("postgresql+asyncpg://pg/db"))
        scoped.setattr(live_browser_e2e, "_run_with_db", lambda *_a: _val(None))
        await live_browser_e2e.run_live_e2e()

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/sbin/libvirtd" if name == "libvirtd" else None)
    no_pnpm_root = tmp_path / "no-pnpm"
    no_pnpm_root.mkdir()
    with pytest.raises(SystemExit, match="pnpm is required"):
        await live_browser_e2e._run_with_db(no_pnpm_root, "postgresql+asyncpg://pg/db", "/usr/sbin/libvirtd")

    seen_settings: list[object] = []
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(live_browser_e2e, "lab_session", lambda *_a: _Ctx(SimpleNamespace()))
    monkeypatch.setattr(
        live_browser_e2e,
        "create_resources",
        lambda *_a: _val((_StubResource(str(uuid4())), _StubResource(str(uuid4())))),
    )
    monkeypatch.setattr(live_browser_e2e, "kvm_supported", lambda _c: _val(False))

    async def _record_settings(s: object, a: object, _p: object) -> None:
        seen_settings.extend([s, a])

    with monkeypatch.context() as scoped:
        scoped.setattr(live_browser_e2e, "_run_services", _record_settings)
        with_db_root = tmp_path / "with-db"
        with_db_root.mkdir()
        await live_browser_e2e._run_with_db(with_db_root, "postgresql+asyncpg://pg/db", "/usr/sbin/libvirtd")
    assert len(seen_settings) == 2

    worker_stops: list[str] = []

    class _Worker:
        def __init__(self, name: str) -> None:
            self.name = name

        async def stop(self) -> None:
            worker_stops.append(self.name)

        async def poll_once(self) -> None:
            worker_stops.append("polled")

    class _FakeApp:
        def __init__(self, state: SimpleNamespace) -> None:
            self.state = state
            self.router = SimpleNamespace(lifespan_context=lambda _app: _Ctx())

    async def _close_agents() -> None:
        worker_stops.append("agents")

    backend_state = SimpleNamespace(
        live_events=SimpleNamespace(close=lambda: worker_stops.append("events")),
        agents=SimpleNamespace(aclose=_close_agents),
        image_worker=_Worker("img"),
        engine=_Worker("eng"),
        event_watcher=_Worker("evt"),
        collector=_Worker("col"),
    )
    monkeypatch.setattr(live_browser_e2e, "create_backend_app", lambda *_a, **_kw: _FakeApp(backend_state))
    monkeypatch.setattr(live_browser_e2e, "create_bootstrap_app", lambda *_a, **_kw: _FakeApp(SimpleNamespace()))
    monkeypatch.setattr(live_browser_e2e, "_serving", lambda _app, *, port, **_kw: _Ctx(f"http://127.0.0.1:{port}"))
    monkeypatch.setattr(live_browser_e2e, "_enroll_agent", lambda *_a: _val(uuid4()))
    monkeypatch.setattr(
        live_browser_e2e,
        "load_identity",
        lambda _dir: SimpleNamespace(
            certificate=tmp_path / "a.crt", key=tmp_path / "a.key", client_ca=tmp_path / "ca.crt"
        ),
    )
    monkeypatch.setattr(live_browser_e2e, "build_agent_app", lambda _s: _FakeApp(SimpleNamespace()))

    async def _run_pw(*_a: object) -> None:
        worker_stops.append("playwright")

    monkeypatch.setattr(live_browser_e2e, "_playwright", _run_pw)

    ports = live_browser_e2e.LabPorts(8001, 8002, 8003)
    pki = tmp_path / "with-db" / "pki"
    b_settings = live_browser_e2e._backend_settings("postgresql+asyncpg://pg/db", pki, False, ports)
    a_settings = live_browser_e2e._agent_settings(tmp_path / "agent-state", 8003, False, (uuid4(), uuid4()))
    await live_browser_e2e._run_services(b_settings, a_settings, "/usr/bin/pnpm")
    assert "playwright" in worker_stops and "polled" in worker_stops and "col" in worker_stops

    with pytest.raises(RuntimeError, match="agent state directory is required"):
        async with AsyncExitStack() as stack:
            await live_browser_e2e._serve_agent(stack, "b", "u", a_settings.model_copy(update={"state_dir": None}))

    monkeypatch.setattr(live_browser_e2e, "load_identity", lambda _dir: None)
    with pytest.raises(RuntimeError, match="agent identity missing"):
        async with AsyncExitStack() as stack:
            await live_browser_e2e._serve_agent(stack, "b", "u", a_settings)
