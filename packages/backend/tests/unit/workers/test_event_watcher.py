"""
Unit tests for ``virtbyte_backend.workers.event_watcher`` and ``integrations.sandbox_policy``.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import platform
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.integrations import sandbox_policy as sp_mod
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import Cluster, ManagedVm, Node, Project
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.workers.event_watcher import EventWatcherOptions, HypervisorEventWatcher
from virtbyte_contracts.agent import CAPABILITY_EVENTS
from virtbyte_contracts.events import HypervisorEvent


def test_sandbox_policy_bpf_and_landlock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "machine", lambda: "unknown-arch")
    assert sp_mod.landlock_abi_version() == 0
    assert sp_mod.build_seccomp_denylist_bpf() is None
    assert sp_mod.restrict_filesystem(tmp_path) is False

    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    bpf = sp_mod.build_seccomp_denylist_bpf()
    assert bpf is not None and len(bpf) % 8 == 0

    class _FakeLibc:
        def __init__(self, *, abi: int = 3, prctl_rc: int = 0, syscall_rc: int = 0) -> None:
            self.abi = abi
            self.prctl_rc = prctl_rc
            self.syscall_rc = syscall_rc

        def syscall(self, nr: int, *_args: object) -> int:
            if nr == 444 and len(_args) == 3 and _args[2] == sp_mod.LANDLOCK_CREATE_RULESET_VERSION:
                return self.abi
            if nr == 444:
                return self.syscall_rc
            if nr == 446:
                return self.prctl_rc
            return 0

        def prctl(self, *_args: object) -> int:
            return self.prctl_rc

    fake_libc = _FakeLibc(abi=2, syscall_rc=99)
    monkeypatch.setattr(sp_mod, "_libc", lambda: fake_libc)
    monkeypatch.setattr(sp_mod, "_add_landlock_path", lambda *_a: None)
    monkeypatch.setattr(os, "close", lambda _fd: None)
    assert sp_mod.landlock_abi_version() == 2
    assert sp_mod.restrict_filesystem(tmp_path) is True

    # Failure in prctl raises OSError
    monkeypatch.setattr(sp_mod, "_libc", lambda: _FakeLibc(abi=2, syscall_rc=99, prctl_rc=-1))
    with pytest.raises(OSError):
        sp_mod.restrict_filesystem(tmp_path)

    # Bad BPF filter size rejected cleanly when prctl fails
    assert bpf is not None
    monkeypatch.setattr(sp_mod, "_libc", lambda: _FakeLibc(prctl_rc=0))
    sp_mod.install_seccomp_filter(bpf)
    monkeypatch.setattr(sp_mod, "_libc", lambda: _FakeLibc(prctl_rc=-1))
    with pytest.raises(OSError):
        sp_mod.install_seccomp_filter(bpf)
    _ = ctypes


async def test_event_watcher_reconcile_ingest_and_refresh(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(database_url)
    node_id = uuid4()
    cluster_id = uuid4()
    vm_id = uuid4()
    libvirt_uuid = uuid4()
    project_id = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c1"))
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n1",
                    endpoint="https://127.0.0.1:8443",
                    certificate_sha256=b"a" * 32,
                    capabilities=[CAPABILITY_EVENTS],
                )
            )
            session.add(Project(id=project_id, name="p1"))
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=libvirt_uuid,
                    name="vm1",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )

        events_to_yield = [
            HypervisorEvent(
                seq=1,
                occurred_at_unix_ms=100,
                source="domain",
                kind="lifecycle",
                domain_uuid=libvirt_uuid,
                domain_name="vm1",
            ),
            HypervisorEvent(
                seq=2, occurred_at_unix_ms=200, source="domain", kind="lifecycle", domain_uuid=None, domain_name=None
            ),
        ]
        stream_calls = 0

        class _FakeAgents:
            @asynccontextmanager
            async def stream_events(
                self, _ep: str, *, pin: bytes, after_seq: int = 0
            ) -> AsyncIterator[AsyncIterator[HypervisorEvent]]:
                _ = (pin, after_seq)
                nonlocal stream_calls
                stream_calls += 1
                if stream_calls == 1:
                    raise AgentError("temporary disconnect")

                async def _iter() -> AsyncIterator[HypervisorEvent]:
                    for ev in events_to_yield:
                        yield ev
                    await asyncio.sleep(5)

                yield _iter()

        polled_domains: list[tuple[UUID, UUID]] = []
        polled_nodes: list[UUID] = []

        class _Refresher:
            async def poll_node(self, nid: UUID) -> bool:
                polled_nodes.append(nid)
                return True

            async def poll_domain(self, nid: UUID, duid: UUID) -> bool:
                polled_domains.append((nid, duid))
                return len(polled_domains) <= 1

        bus = LiveEventBus()
        watcher = HypervisorEventWatcher(
            db,
            _FakeAgents(),
            bus,
            EventWatcherOptions(refresher=_Refresher(), sync_interval=0.05, refresh_debounce_seconds=0.02),
        )
        # Reconcile + start + ingest + stop
        await watcher.ingest_node_event(
            node_id=node_id,
            cluster_id=cluster_id,
            event=events_to_yield[0],
            refresh=True,
        )
        await asyncio.sleep(0.06)
        assert (node_id, libvirt_uuid) in polled_domains

        # Unmanaged event triggers poll_node fallback
        await watcher._refresh_batch(
            node_id,
            [
                LiveEventNotice(
                    seq=1,
                    occurred_at_unix_ms=10,
                    source="domain",
                    kind="lifecycle",
                    node_id=node_id,
                    cluster_id=cluster_id,
                    vm_id=None,
                    domain_uuid=None,
                )
            ],
        )
        assert node_id in polled_nodes

        # DomainRefresher returning False triggers poll_node fallback
        await watcher._refresh_batch(
            node_id,
            [
                LiveEventNotice(
                    seq=2,
                    occurred_at_unix_ms=20,
                    source="domain",
                    kind="lifecycle",
                    node_id=node_id,
                    cluster_id=cluster_id,
                    vm_id=vm_id,
                    domain_uuid=libvirt_uuid,
                )
            ],
        )
        assert len(polled_nodes) == 2

        monkeypatch.setattr("virtbyte_backend.workers.event_watcher.RECONNECT_BACKOFF_SECONDS", (0.01,))
        watcher.start()
        watcher.start()  # idempotent
        await asyncio.sleep(0.08)
        await watcher.stop()
        bus.close()
        _ = (AsyncMock, SimpleNamespace)
    finally:
        await db.dispose()
