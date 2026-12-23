"""
Health, readiness, metrics, request metrics, the static frontend and logging.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from harness import LocalBackend, local_settings, running_local_backend
from node_support import add_node
from sqlalchemy import text

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.main import create_app
from virtbyte_backend.models import DEFAULT_PROJECT_ID, ManagedVm, OperationTask
from virtbyte_backend.observability.logs import configure_logging
from virtbyte_backend.security.metrics_token import load_token
from virtbyte_backend.services import metrics as metrics_module
from virtbyte_backend.services.metrics import Snapshot
from virtbyte_backend.settings import ConfigurationError
from virtbyte_contracts.observation import NodeObservation

TOKEN = "ab" * 32
AUTH = {"authorization": f"Bearer {TOKEN}"}
HOST = {
    "hostname": "kvm1",
    "os": "Linux",
    "kernel": "6",
    "architecture": "x86_64",
    "cpu_model": "cpu",
    "logical_cpus": 8,
    "memory_total_bytes": 1000,
    "memory_available_bytes": 400,
    "uptime_seconds": 1,
    "kvm_present": True,
    "kvm_accessible": True,
    "filesystems": [],
    "interfaces": [],
}


def token_file(tmp_path: Path, content: str = TOKEN + "\n", mode: int = 0o600) -> Path:
    path = tmp_path / "metrics.token"
    path.write_text(content)
    path.chmod(mode)
    return path


@pytest.fixture
async def scraped(database_url: str, tmp_path: Path) -> AsyncIterator[LocalBackend]:
    settings = local_settings(database_url, metrics_token_file=token_file(tmp_path))
    async with running_local_backend(settings) as running:
        yield running


def observation(**host: object) -> NodeObservation:
    return NodeObservation.model_validate(
        {
            "collected_at_unix_ms": 1,
            "host": HOST | host,
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [
                    {"uuid": str(uuid4()), "name": "a", "state": "running", "vcpus": 1, "memory_bytes": 1},
                    {"uuid": str(uuid4()), "name": "b", "state": "stopped", "vcpus": 1, "memory_bytes": 1},
                ],
            },
        }
    )


async def scrape(local: LocalBackend) -> str:
    response = await local.browser.get("/metrics", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.text


async def test_liveness_needs_no_database_and_readiness_checks_the_schema(local: LocalBackend) -> None:
    live = await local.browser.get("/healthz")
    ready = await local.browser.get("/readyz")
    async with local.services.database.transaction() as session:
        await session.execute(text("UPDATE alembic_version SET version_num = '0001'"))
    behind = await local.browser.get("/readyz")

    assert live.json() == {"status": "ok"} and ready.json() == {"status": "ready"}
    assert behind.status_code == 503 and "revision" in behind.json()["detail"]


async def test_readiness_fails_but_liveness_holds_when_the_database_is_down(
    local: LocalBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> object:
        raise ConnectionError("database is down")

    monkeypatch.setattr(local.services.database, "transaction", broken)

    live = await local.browser.get("/healthz")
    ready = await local.browser.get("/readyz")

    assert live.status_code == 200
    assert ready.status_code == 503 and ready.json()["detail"] == "database unavailable"


async def test_metrics_do_not_exist_without_a_token_file(local: LocalBackend) -> None:
    assert (await local.browser.get("/metrics", headers=AUTH)).status_code == 404


async def test_metrics_need_the_bearer_token_and_a_trusted_host(scraped: LocalBackend) -> None:
    anonymous = await scraped.browser.get("/metrics")
    wrong = await scraped.browser.get("/metrics", headers={"authorization": "Bearer " + "0" * 64})
    session = await scraped.browser.get("/auth/session")
    cookie_only = await scraped.browser.get("/metrics")
    elsewhere = await scraped.browser.get("/metrics", headers=AUTH | {"host": "evil.example"})
    allowed = await scraped.browser.get("/metrics", headers=AUTH)

    assert (anonymous.status_code, wrong.status_code) == (401, 401)
    assert session.status_code == 200 and cookie_only.status_code == 401
    assert elsewhere.status_code == 404
    assert allowed.status_code == 200 and allowed.headers["cache-control"] == "no-store"
    assert allowed.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert anonymous.headers["www-authenticate"] == "Bearer"

    for host in ("[::1]", "[::1]:8000", "LOCALHOST"):
        assert (await scraped.browser.get("/metrics", headers=AUTH | {"host": host})).status_code == 200

    for host in ("evil.example@localhost", "localhost:bad", "localhost/path", "localhost?extra"):
        assert (await scraped.browser.get("/metrics", headers=AUTH | {"host": host})).status_code == 404


async def test_metrics_hosts_are_explicitly_configurable(database_url: str, tmp_path: Path) -> None:
    settings = local_settings(
        database_url, metrics_token_file=token_file(tmp_path), metrics_allowed_hosts=" backend, ,"
    )
    async with running_local_backend(settings) as local:
        allowed = await local.browser.get("/metrics", headers=AUTH | {"host": "backend:8000"})
        refused = await local.browser.get("/metrics", headers=AUTH)
        operator = await local.browser.get("/api/v1/projects", headers={"host": "backend:8000"})

    assert allowed.status_code == 200
    assert refused.status_code == 404
    assert operator.status_code == 403


async def test_the_snapshot_describes_nodes_vms_tasks_and_reservations(scraped: LocalBackend) -> None:
    node = await add_node(scraped)
    await scraped.services.nodes.record_observation(node, observation(cpu_usage_percent=50.0))

    text_ = await scrape(scraped)

    assert 'virtbyte_nodes{state="online"} 1.0' in text_
    assert 'virtbyte_nodes{state="offline"} 0.0' in text_
    assert 'virtbyte_observed_vms{state="running"} 1.0' in text_
    assert 'virtbyte_observed_vms{state="stopped"} 1.0' in text_
    assert "virtbyte_host_memory_bytes 1000.0" in text_
    assert "virtbyte_host_memory_available_bytes 400.0" in text_
    assert "virtbyte_host_cpu_measured_cores 8.0" in text_
    assert "virtbyte_host_cpu_busy_cores 4.0" in text_
    assert 'virtbyte_node_observations{collector="host",state="fresh"} 1.0' in text_
    assert "virtbyte_metrics_collection_duration_seconds" in text_


async def test_stale_revoked_and_unsampled_hosts_never_pass_as_fresh_utilization(scraped: LocalBackend) -> None:
    kept = await add_node(scraped, "kept")
    gone = await add_node(scraped, "gone")
    await scraped.services.nodes.record_observation(kept, observation())
    await scraped.services.nodes.record_observation(gone, observation())
    await scraped.services.nodes.revoke(gone, audit=AuditContext("t", "t"))

    fresh = await scrape(scraped)
    scraped.clock.advance(timedelta(minutes=5))
    stale = await scrape(scraped)

    assert 'virtbyte_nodes{state="revoked"} 1.0' in fresh
    assert "virtbyte_host_memory_bytes 1000.0" in fresh
    assert "virtbyte_host_cpu_measured_cores 0.0" in fresh
    assert "virtbyte_host_memory_bytes 0.0" in stale
    assert 'virtbyte_node_observations{collector="host",state="stale"} 1.0' in stale


async def test_labels_never_carry_names_ids_or_error_text(scraped: LocalBackend) -> None:
    node = await add_node(scraped, "secret-hostname")
    await scraped.services.nodes.record_observation(node, observation())
    await scraped.services.nodes.record_failure(node, "boom at 10.1.2.3")

    body = await scrape(scraped)

    assert "secret-hostname" not in body and "10.1.2.3" not in body
    assert str(node) not in body and "kvm1" not in body


async def test_a_failing_snapshot_is_a_503_not_a_zero(scraped: LocalBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> object:
        raise RuntimeError("statement timeout")

    monkeypatch.setattr(metrics_module, "_snapshot", broken)

    response = await scraped.browser.get("/metrics", headers=AUTH)

    assert response.status_code == 503 and "virtbyte_nodes" not in response.text


async def test_scrapes_are_bounded_in_concurrency(scraped: LocalBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    entered = 0
    both_inside = asyncio.Event()
    release = asyncio.Event()
    original = metrics_module._snapshot

    async def slow(database: Database, policy: FreshnessPolicy, now: datetime) -> Snapshot:
        nonlocal entered
        entered += 1
        if entered == 2:
            both_inside.set()

        await release.wait()
        return await original(database, policy, now)

    monkeypatch.setattr(metrics_module, "_snapshot", slow)
    first = [asyncio.create_task(scraped.browser.get("/metrics", headers=AUTH)) for _ in range(2)]
    await asyncio.wait_for(both_inside.wait(), timeout=2.0)

    third = await scraped.browser.get("/metrics", headers=AUTH)
    release.set()
    done = await asyncio.gather(*first)

    assert third.status_code == 503
    assert third.json()["detail"] == "too many scrapes"
    assert [r.status_code for r in done] == [200, 200]


async def test_task_and_reservation_gauges_count_recovery_and_expired_leases(scraped: LocalBackend) -> None:
    node = await add_node(scraped)
    past = datetime.now(UTC) - timedelta(minutes=5)
    async with scraped.services.database.transaction() as session:
        vms = [
            ManagedVm(
                project_id=DEFAULT_PROJECT_ID, node_id=node, libvirt_uuid=uuid4(), name=name, vcpus=3, memory_bytes=4096
            )
            for name in ("one", "two")
        ]
        session.add_all(vms)
        await session.flush()
        for vm, status, kind, held in ((vms[0], "RUNNING", "claim", False), (vms[1], "WAITING", "start", True)):
            session.add(
                OperationTask(
                    project_id=vm.project_id,
                    vm_id=vm.id,
                    node_id=node,
                    command_id=uuid4(),
                    command={},
                    kind=kind,
                    generation=1,
                    status=status,
                    next_attempt_at=past,
                    deadline=past,
                    lease_until=past if status == "RUNNING" else None,
                    requires_operator=held,
                )
            )

    body = await scrape(scraped)

    assert "virtbyte_reserved_vcpus 6.0" in body
    assert "virtbyte_reserved_memory_bytes 8192.0" in body
    assert "virtbyte_task_expired_leases 1.0" in body
    assert "virtbyte_tasks_recovery_required 1.0" in body
    assert 'virtbyte_tasks{kind="claim",status="RUNNING"} 1.0' in body


async def test_request_metrics_use_route_templates_and_bounded_methods(scraped: LocalBackend) -> None:
    await scraped.browser.get("/healthz")
    await scraped.browser.get("/api/v1/nodes/00000000-0000-0000-0000-000000000001")
    await scraped.browser.get("/no/such/page/1234")
    await scraped.browser.request("BREW", "/healthz")

    body = await scrape(scraped)

    assert 'virtbyte_http_requests_total{method="GET",route="/healthz",status_class="2xx"}' in body
    assert 'route="/api/v1/nodes/{node_id}"' in body
    assert 'route="unmatched"' in body and 'method="OTHER"' in body
    assert "/no/such/page/1234" not in body
    assert "00000000-0000-0000-0000-000000000001" not in body
    assert "virtbyte_http_in_flight 1.0" in body
    assert "virtbyte_http_response_duration_seconds_bucket" in body


@pytest.mark.parametrize(
    ("content", "mode", "message"),
    [
        ("not hex\n", 0o600, "64 hexadecimal"),
        ("AB" * 32, 0o600, "64 hexadecimal"),
        (TOKEN, 0o644, "mode 0600"),
        (TOKEN + " " * 200, 0o600, "too large"),
    ],
)
def test_the_token_file_must_be_private_and_well_formed(tmp_path: Path, content: str, mode: int, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        load_token(token_file(tmp_path, content, mode))


def test_a_symlinked_or_missing_token_file_is_refused(tmp_path: Path) -> None:
    real = token_file(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(real)

    with pytest.raises(ConfigurationError, match="regular file"):
        load_token(link)
    with pytest.raises(ConfigurationError, match="unreadable"):
        load_token(tmp_path / "missing")
    assert load_token(real).matches(f"Bearer {TOKEN}")
    assert not load_token(real).matches(None)


async def test_the_backend_serves_the_built_frontend_but_never_for_api_paths(database_url: str, tmp_path: Path) -> None:
    site = tmp_path / "dist"
    (site / "assets").mkdir(parents=True)
    (site / "index.html").write_text("<html>app</html>")
    (site / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("secret")
    settings = local_settings(database_url, frontend_dir=site)

    async with running_local_backend(settings) as running:
        index = await running.browser.get("/")
        client_route = await running.browser.get("/projects/abc/images")
        asset = await running.browser.get("/assets/app.js")
        traversal = await running.browser.get("/..%2fsecret.txt")
        api_miss = await running.browser.get("/api/v1/nope")
        health = await running.browser.get("/healthz")

    assert index.text == client_route.text == "<html>app</html>"
    assert asset.text == "console.log(1)"
    assert "secret" not in traversal.text
    assert api_miss.status_code == 404 and "app" not in api_miss.text
    assert health.json() == {"status": "ok"}


async def test_the_backend_serves_nextjs_static_export_assets(database_url: str, tmp_path: Path) -> None:
    site = tmp_path / "out"
    (site / "_next" / "static").mkdir(parents=True)
    (site / "index.html").write_text("<html>next</html>")
    (site / "_next" / "static" / "chunk.js").write_text("console.log('next')")

    async with running_local_backend(local_settings(database_url, frontend_dir=site)) as running:
        index = await running.browser.get("/")
        chunk = await running.browser.get("/_next/static/chunk.js")

    assert index.text == "<html>next</html>"
    assert chunk.text == "console.log('next')"


def test_a_frontend_directory_without_a_build_is_refused(database_url: str, tmp_path: Path) -> None:
    app: FastAPI | None = None
    with pytest.raises(FileNotFoundError, match="build the frontend"):
        app = create_app(local_settings(database_url, frontend_dir=tmp_path))
    assert app is None


def test_json_logs_are_one_object_per_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")

    logging.getLogger("virtbyte.test").info("hello %s", "world")
    try:
        raise ValueError("bad")
    except ValueError:
        logging.getLogger("virtbyte.test").exception("failed")

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line]
    assert lines[0]["message"] == "hello world" and lines[0]["level"] == "INFO"
    assert "ValueError" in lines[1]["exception"]
