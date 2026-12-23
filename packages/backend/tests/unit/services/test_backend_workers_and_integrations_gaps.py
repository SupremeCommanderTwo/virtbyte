"""
Unit tests closing coverage gaps in backend integrations, workers, server entrypoint,
ISO/image pool media, and operations HA automation.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
import uvicorn

from virtbyte_backend import server as backend_server
from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.storage_transfer import ResourceAttribution
from virtbyte_backend.errors import (
    ContentLibrarySyncError,
    ImageLimitError,
    ImageProjectMissingError,
    InvalidRequestError,
    NodeUnavailableError,
    ProjectNotFoundError,
)
from virtbyte_backend.integrations import image_tool, library_feed, sandbox_policy
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import Cluster, IdentityUser, ImageVersion, IsoImage, Node, Project
from virtbyte_backend.schemas.images import ImageUrlPullRequest
from virtbyte_backend.schemas.operations_ha import ApiTokenCreate, ScheduledTaskCreate
from virtbyte_backend.schemas.storage_ops import IsoUrlPullRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.images.pool_media import ImagePoolLimits, PoolMediaCoordinator
from virtbyte_backend.services.operations_ha.automation import AutomationService
from virtbyte_backend.services.storage_ops.isos import IsoLibraryCoordinator
from virtbyte_backend.settings import BackendSettings
from virtbyte_backend.workers.tasks.engine import TaskEngine, TaskEngineOptions


async def test_library_feed_and_image_tool_and_sandbox_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # library_feed.FeedFetcher
    payload = b"hello-image-bytes"
    sha = hashlib.sha256(payload).hexdigest()

    def _handler(request: httpx.Request) -> httpx.Response:
        if "fail" in str(request.url):
            return httpx.Response(502, request=request)
        if "big" in str(request.url):
            return httpx.Response(200, content=b"x" * 100, request=request)
        return httpx.Response(200, content=payload, request=request)

    class _MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["transport"] = httpx.MockTransport(_handler)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)
    fetcher = library_feed.HttpxFeedFetcher()
    with pytest.raises(ContentLibrarySyncError, match="failed to fetch"):
        await fetcher.get_bytes("https://93.184.216.34/fail", max_bytes=100)
    with pytest.raises(ContentLibrarySyncError, match="exceeds"):
        await fetcher.get_bytes("https://93.184.216.34/big", max_bytes=10)
    assert await fetcher.get_bytes("https://93.184.216.34/ok", max_bytes=100) == payload

    bad_fetcher = AsyncMock()
    bad_fetcher.get_bytes.return_value = b"{not-json"
    with pytest.raises(ContentLibrarySyncError, match="invalid library feed"):
        await library_feed.fetch_feed_manifest("https://93.184.216.34/feed.json", bad_fetcher)

    bad_fetcher.get_bytes.return_value = payload
    store = ImageStore(tmp_path / "images")
    with pytest.raises(ContentLibrarySyncError, match="byte length"):
        await library_feed.download_and_verify_item(
            library_feed.RemoteArtifact("https://93.184.216.34/a.qcow2", sha, 999),
            bad_fetcher,
            store,
            uuid4(),
        )
    with pytest.raises(ContentLibrarySyncError, match="SHA-256"):
        await library_feed.download_and_verify_item(
            library_feed.RemoteArtifact("https://93.184.216.34/a.qcow2", "0" * 64, len(payload)),
            bad_fetcher,
            store,
            uuid4(),
        )
    rel, _ = await library_feed.download_and_verify_item(
        library_feed.RemoteArtifact("https://93.184.216.34/a.qcow2", sha, len(payload)),
        bad_fetcher,
        store,
        uuid4(),
    )
    assert (tmp_path / "images" / rel).is_file()

    # image_tool helpers
    assert "PATH" in image_tool._subprocess_env("bwrap")
    monkeypatch.setenv("PYTHONPATH", "/app/src")
    assert image_tool._subprocess_env("container")["PYTHONPATH"] == "/app/src"

    no_out_proc = MagicMock(stdout=None)
    with pytest.raises(image_tool.ToolError, match="no output"):
        await image_tool._read_limited(no_out_proc)

    big_stdout = AsyncMock()
    big_stdout.read.side_effect = [b"x" * (image_tool.MAX_OUTPUT_BYTES + 1)]
    with pytest.raises(image_tool.ToolError, match="too much"):
        await image_tool._read_limited(MagicMock(stdout=big_stdout))

    monkeypatch.setattr(os, "killpg", MagicMock(side_effect=ProcessLookupError))
    image_tool._kill(MagicMock(pid=99999))
    with pytest.raises(image_tool.ToolError, match="invalid JSON"):
        image_tool._json("{bad")
    with pytest.raises(image_tool.ToolError, match="unexpected document"):
        image_tool._json("[]")

    # sandbox_policy branches
    bpf = sandbox_policy.build_seccomp_denylist_bpf()
    assert bpf is not None and len(bpf) % 8 == 0
    monkeypatch.setitem(sandbox_policy._ARCH_MAP, "riscv64", None)
    fake_libc = MagicMock()
    fake_libc.prctl.return_value = -1
    monkeypatch.setattr(sandbox_policy, "_libc", lambda: fake_libc)
    with pytest.raises(OSError):
        sandbox_policy.install_seccomp_filter(bpf)
    # 1. syscall returns ABI=1 then -1 -> ruleset creation OSError
    fake_libc.syscall.side_effect = [1, -1]
    with pytest.raises(OSError):
        sandbox_policy.restrict_filesystem(tmp_path, readonly_paths=())
    # 2. syscall returns ABI=1, ruleset_fd=99, then -1 in _add_landlock_path
    monkeypatch.setattr(os, "close", lambda _fd: None)
    fake_libc.syscall.side_effect = [1, 99, -1]
    with pytest.raises(OSError):
        sandbox_policy.restrict_filesystem(tmp_path, readonly_paths=())


async def test_agent_base_and_backend_server_gaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # AgentClient.ensure_image_stream cache hit, upload, and error
    agent_client = MagicMock(spec=AgentClient)
    http_client = AsyncMock()
    agent_client._client = AsyncMock(return_value=http_client)
    agent_client._timeouts = MagicMock(return_value=10.0)
    addr = AgentAddress("https://agent:8443", b"\x01" * 32)
    sha = "a" * 64

    http_client.head.return_value = httpx.Response(200, headers={"x-image-bytes": "123"})

    empty_chunks: tuple[bytes, ...] = ()

    async def _empty_chunks() -> AsyncIterator[bytes]:
        for chunk in empty_chunks:
            yield chunk

    await AgentClient.ensure_image_stream(agent_client, addr, sha256=sha, size=123, chunks_factory=_empty_chunks)
    http_client.put.assert_not_awaited()

    http_client.head.return_value = httpx.Response(404)
    http_client.put.side_effect = httpx.ConnectError("down")
    with pytest.raises(AgentError, match="image transfer failed"):
        await AgentClient.ensure_image_stream(agent_client, addr, sha256=sha, size=123, chunks_factory=_empty_chunks)

    # server.py _serve & run
    pem = tmp_path / "dummy.pem"
    pem.write_text("dummy", encoding="utf-8")
    settings = BackendSettings(
        database_url="postgresql+asyncpg://u:p@127.0.0.1/db",
        console_secret="x" * 64,
        node_issuer_cert=pem,
        node_issuer_key=pem,
        agent_client_ca=pem,
        enrollment_cert=pem,
        enrollment_key=pem,
    )
    served = AsyncMock()
    monkeypatch.setattr(backend_server, "create_app", lambda _s: MagicMock())
    monkeypatch.setattr(backend_server, "create_bootstrap_app", lambda _s: MagicMock())
    monkeypatch.setattr(uvicorn, "Server", lambda _cfg: SimpleNamespace(serve=served))
    monkeypatch.setattr(uvicorn, "Config", lambda *a, **k: SimpleNamespace(a=a, k=k))
    await backend_server._serve(settings)
    assert served.await_count == 2


async def test_isos_pool_media_and_automation_gaps(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    try:
        async with db.transaction() as session:
            cluster = Cluster(id=uuid4(), name="c-ops")
            project = Project(id=uuid4(), name="p-ops")
            node = Node(
                id=uuid4(),
                cluster_id=cluster.id,
                name="n-ops",
                endpoint="https://10.0.0.9:8443",
                certificate_sha256=b"\x09" * 32,
                capabilities=["storage_admin"],
                last_seen_at=now,
            )
            user = IdentityUser(id=uuid4(), issuer="local", subject="local:auto", username="auto", display_name="Auto")
            session.add_all([cluster, project, user])
            await session.flush()
            session.add(node)
            await session.flush()

            # IsoLibraryCoordinator branches
            freshness = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
            admission = Admission(session, freshness, lambda: now)
            support = MagicMock()
            support.require_agents.return_value = AsyncMock()
            support.require_storage_node = AsyncMock(return_value=node)
            store = AsyncMock()
            support.require_store.return_value = store
            iso_coord = IsoLibraryCoordinator(session, admission, MagicMock(), support)

            pool_iso = IsoImage(
                id=uuid4(),
                project_id=project.id,
                node_id=None,
                pool_uuid=uuid4(),
                volume_name="bad.iso",
                name="bad.iso",
                sha256="c" * 64,
                size_bytes=10,
                state="UPLOADING",
            )
            session.add(pool_iso)
            await session.flush()
            with pytest.raises(InvalidRequestError, match="missing libvirt pool"):
                await iso_coord._upload_iso_to_pool(pool_iso, AsyncMock())
            with pytest.raises(InvalidRequestError, match="missing node_id"):
                await iso_coord._delete_pool_iso_volume(pool_iso, strict=True)
            await iso_coord._delete_pool_iso_volume(pool_iso, strict=False)

            support.require_agents.return_value.pull_pool_volume_from_url.side_effect = AgentError("agent down")
            with pytest.raises(ProjectNotFoundError):
                await iso_coord.pull_iso_from_url(
                    uuid4(),
                    IsoUrlPullRequest(
                        name="x.iso",
                        source_url="https://93.184.216.34/x.iso",
                        node_id=node.id,
                        pool_uuid=uuid4(),
                    ),
                )
            with pytest.raises(InvalidRequestError, match="agent down"):
                await iso_coord.pull_iso_from_url(
                    project.id,
                    IsoUrlPullRequest(
                        name="x.iso",
                        source_url="https://93.184.216.34/x.iso",
                        node_id=node.id,
                        pool_uuid=uuid4(),
                    ),
                )

            # PoolMediaCoordinator branches
            pm_none = PoolMediaCoordinator(session, None)
            bad_img = ImageVersion(
                id=uuid4(),
                project_id=project.id,
                name="img-bad",
                source_sha256="d" * 64,
                source_bytes=10,
                sha256="d" * 64,
                file_bytes=10,
                virtual_bytes=1 << 30,
                source_format="qcow2",
                state="UPLOADING",
                node_id=None,
                pool_uuid=uuid4(),
                volume_name="img.qcow2",
            )
            session.add(bad_img)
            await session.flush()
            bad_img.state = "READY"
            with pytest.raises(InvalidRequestError, match="missing node_id"):
                await pm_none.delete_image(bad_img)
            bad_img.node_id = node.id
            bad_img.state = "FAILED"
            await session.flush()
            bad_img.state = "READY"
            with pytest.raises(NodeUnavailableError):
                await pm_none.delete_image(bad_img)

            pm = PoolMediaCoordinator(session, support.require_agents())
            with pytest.raises(ImageProjectMissingError):
                await pm.pull_image(
                    uuid4(),
                    ImageUrlPullRequest(
                        name="u",
                        source_url="https://93.184.216.34/u.qcow2",
                        node_id=node.id,
                        pool_uuid=uuid4(),
                    ),
                    ResourceAttribution("admin", user.id),
                    ImagePoolLimits(max_versions=5, max_reserved_bytes=1 << 30),
                )
            with pytest.raises(ImageLimitError):
                await pm.pull_image(
                    project.id,
                    ImageUrlPullRequest(
                        name="u",
                        source_url="https://93.184.216.34/u.qcow2",
                        node_id=node.id,
                        pool_uuid=uuid4(),
                    ),
                    ResourceAttribution("admin", user.id),
                    ImagePoolLimits(max_versions=1, max_reserved_bytes=1 << 30),
                )

            # AutomationService branches
            auto = AutomationService(session, lambda: now)
            with pytest.raises(ProjectNotFoundError):
                await auto.create_schedule(
                    uuid4(),
                    ScheduledTaskCreate(name="s1", action="snapshot", cron_expr="0 * * * *"),
                    actor="admin",
                )
            with pytest.raises(InvalidRequestError):
                await auto.run_schedule_now(project.id, uuid4(), actor="admin")
            sched = await auto.create_schedule(
                project.id,
                ScheduledTaskCreate(name="s1", action="snapshot", cron_expr="0 * * * *"),
                actor="admin",
            )
            assert (await auto.run_schedule_now(project.id, sched.id, actor="admin")).status == "TRIGGERED"
            with pytest.raises(InvalidRequestError):
                await auto.delete_profile(uuid4())

            p = Principal(user_id=user.id, display_name="Auto", platform_admin=True)
            created_tok = await auto.create_token(
                ApiTokenCreate(name="ci", platform_admin=True, expires_in_days=5), principal=p
            )
            assert await auto.authenticate_bearer("bad-prefix") is None
            authed = await auto.authenticate_bearer(created_tok.plaintext_token)
            assert authed is not None and authed.user_id == user.id
            await auto.revoke_token(created_tok.id, actor="admin")
            assert await auto.authenticate_bearer(created_tok.plaintext_token) is None
            with pytest.raises(InvalidRequestError):
                await auto.revoke_token(uuid4(), actor="admin")

            # TaskEngine._renew & _holds_leadership quick unit paths
            engine = TaskEngine(
                db, support.require_agents(), TaskEngineOptions(clock=lambda: now, interval=1.0, concurrency=2)
            )
            assert await engine._holds_leadership() is True
            fake_delivery = SimpleNamespace(task_id=uuid4(), claim_epoch=1)
            assert await engine._renew(fake_delivery) is False  # type: ignore[arg-type]
    finally:
        await db.dispose()
