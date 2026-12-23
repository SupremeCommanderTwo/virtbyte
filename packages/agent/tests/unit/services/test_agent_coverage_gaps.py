"""
Targeted unit tests covering error branches and edge cases across agent services and integrations.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import shutil
import socket
import ssl
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException
from libvirtpy.client import AsyncLibvirtClient, DomainLifecycle
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.rpc.errors import (
    InvalidArgumentError,
    LibvirtError,
    NoDomainError,
    NoNodeDeviceError,
    NoStorageVolumeError,
    NotSupportedError,
)

from virtbyte_agent.domain.operation_errors import (
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
)
from virtbyte_agent.integrations import image_validator as iv_mod
from virtbyte_agent.integrations import url_pull as up_mod
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.security.state import KEY_FILE, StateError
from virtbyte_agent.services import enrollment as enr_mod
from virtbyte_agent.services.enrollment import BootstrapTarget, EnrollmentFailedError
from virtbyte_agent.services.events import HypervisorEventHub
from virtbyte_agent.services.guest_device import GuestDeviceService, _build_pci_hostdev
from virtbyte_agent.services.guest_inspect import collect_guest_details
from virtbyte_agent.services.iso_media import IsoMedia
from virtbyte_agent.services.online_ops import OnlineOpsHandler
from virtbyte_contracts.commands import (
    CommandKind,
    CommandOutcome,
    CommandRequest,
    ConfigureSpec,
    DiskResizeSpec,
    ExtraNicSpec,
    HardwareProfile,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    VmCloneSpec,
)
from virtbyte_contracts.guest_device import (
    GuestFstrimSpec,
    GuestVcpuToggleSpec,
    HostDeviceActionSpec,
    HostDeviceAttachSpec,
)
from virtbyte_contracts.storage import IsoSource


def _deadline() -> int:
    return int((time.time() + 120) * 1000)


async def test_online_ops_hotplug_resize_and_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    pool, net, vm, guest = uuid4(), uuid4(), uuid4(), uuid4()
    client = AsyncLibvirtClient(AsyncFakeTransport())
    await client.define_domain(
        f"<domain type='kvm'><name>vm-ops</name><uuid>{guest}</uuid>"
        "<memory unit='MiB'>512</memory><vcpu>2</vcpu><os><type>hvm</type></os></domain>"
    )
    await client.define_pool(
        f"<pool type='dir'><name>p0</name><uuid>{pool}</uuid><target><path>/tmp/p0</path></target></pool>"
    )
    await client.define_network(f"<network><name>n0</name><uuid>{net}</uuid></network>")

    ops = OnlineOpsHandler(client, frozenset({pool}), networks=frozenset({net}))
    base = {
        "command_id": uuid4(),
        "node_id": uuid4(),
        "project_id": uuid4(),
        "vm_id": vm,
        "libvirt_uuid": guest,
        "generation": 1,
        "deadline_unix_ms": _deadline(),
    }

    # Missing specs & stopped VM refusal
    no_cpu = await ops.hot_plug_cpu_mem(CommandRequest(**base, kind=CommandKind.CLAIM))
    assert no_cpu.stage == "refused"
    not_running = await ops.hot_plug_cpu_mem(
        CommandRequest(**base, kind=CommandKind.HOT_PLUG_CPU_MEM, hot_plug_cpu_mem=HotPlugCpuMemSpec(vcpus=4))
    )
    assert not_running.stage == "not-running"

    monkeypatch.setattr(client, "get_domain_state", AsyncMock(return_value=1))  # RUNNING
    monkeypatch.setattr(client, "set_domain_vcpus", AsyncMock())
    monkeypatch.setattr(client, "set_domain_memory", AsyncMock())
    hp_ok = await ops.hot_plug_cpu_mem(
        CommandRequest(
            **base,
            kind=CommandKind.HOT_PLUG_CPU_MEM,
            hot_plug_cpu_mem=HotPlugCpuMemSpec(vcpus=4, memory_mib=1024),
        )
    )
    assert hp_ok.outcome is CommandOutcome.SUCCEEDED

    # hot_plug_device: disk attach/detach & NIC unapproved
    monkeypatch.setattr(client, "create_pool_volume", AsyncMock())
    monkeypatch.setattr(client, "lookup_pool_volume", AsyncMock(side_effect=NoStorageVolumeError("gone")))
    monkeypatch.setattr(client, "get_pool_volume_path", AsyncMock(return_value=f"/tmp/p0/virtbyte-{vm}-data0.qcow2"))
    monkeypatch.setattr(client, "attach_domain_device", AsyncMock())
    monkeypatch.setattr(client, "detach_domain_device", AsyncMock())

    for action in ("attach_disk", "detach_disk"):
        res = await ops.hot_plug_device(
            CommandRequest(
                **base,
                kind=CommandKind.HOT_PLUG_DEVICE,
                hot_plug_device=HotPlugDeviceSpec(
                    action=action,
                    storage_pool_uuid=pool,
                    volume_name=f"virtbyte-{vm}-data0.qcow2",
                    target_dev="vdb",
                    size_gib=2,
                ),
            )
        )
        assert res.outcome is CommandOutcome.SUCCEEDED

    bad_nic = await ops.hot_plug_device(
        CommandRequest(
            **base,
            kind=CommandKind.HOT_PLUG_DEVICE,
            hot_plug_device=HotPlugDeviceSpec(
                action="attach_nic",
                nic=ExtraNicSpec(network_uuid=uuid4(), mac="52:54:00:00:00:99", slot=1),
            ),
        )
    )
    assert bad_nic.stage == "not-approved"

    for action in ("attach_nic", "detach_nic"):
        nic_res = await ops.hot_plug_device(
            CommandRequest(
                **base,
                kind=CommandKind.HOT_PLUG_DEVICE,
                hot_plug_device=HotPlugDeviceSpec(
                    action=action,
                    nic=ExtraNicSpec(network_uuid=net, mac="52:54:00:00:00:99", slot=1),
                ),
            )
        )
        assert nic_res.outcome is CommandOutcome.SUCCEEDED

    # resize_disk online + offline
    monkeypatch.setattr(client, "resize_domain_block", AsyncMock())
    rs_on = await ops.resize_disk(
        CommandRequest(
            **base,
            kind=CommandKind.DISK_RESIZE,
            disk_resize=DiskResizeSpec(
                storage_pool_uuid=pool,
                volume_name=f"virtbyte-{vm}-root.qcow2",
                target_dev="vda",
                new_capacity_bytes=2 << 30,
            ),
        )
    )
    assert rs_on.outcome is CommandOutcome.SUCCEEDED

    monkeypatch.setattr(client, "get_domain_state", AsyncMock(return_value=5))  # STOPPED
    monkeypatch.setattr(client, "resize_pool_volume", AsyncMock())
    rs_off = await ops.resize_disk(
        CommandRequest(
            **base,
            kind=CommandKind.DISK_RESIZE,
            disk_resize=DiskResizeSpec(
                storage_pool_uuid=pool,
                volume_name=f"virtbyte-{vm}-root.qcow2",
                target_dev="vda",
                new_capacity_bytes=2 << 30,
            ),
        )
    )
    assert rs_off.outcome is CommandOutcome.SUCCEEDED

    # clone_vm: already cloned, linked, full, and unapproved network
    clone_spec = VmCloneSpec(
        source_vm_id=vm,
        source_pool_uuid=pool,
        source_root_volume=f"virtbyte-{vm}-root.qcow2",
        target_pool_uuid=pool,
        target_name="cloned-vm",
        network_uuid=net,
        mac="52:54:00:11:22:33",
        vcpus=1,
        memory_mib=512,
        disk_gib=2,
        hardware=HardwareProfile(),
        linked=True,
    )
    already = await ops.clone_vm(CommandRequest(**base, kind=CommandKind.VM_CLONE, vm_clone=clone_spec))
    assert already.stage == "already-cloned"

    new_guest = uuid4()
    monkeypatch.setattr(ops, "_lookup", AsyncMock(return_value=None))
    dl_stub = AsyncMock(return_value=SimpleNamespace(read=AsyncMock(return_value=b""), close=AsyncMock()))
    ul_stub = AsyncMock(return_value=SimpleNamespace(write=AsyncMock(), close=AsyncMock()))
    monkeypatch.setattr(client, "download_pool_volume", dl_stub)
    monkeypatch.setattr(client, "upload_pool_volume", ul_stub)
    monkeypatch.setattr(client, "define_domain", AsyncMock())
    cloned = await ops.clone_vm(
        CommandRequest(**(base | {"libvirt_uuid": new_guest}), kind=CommandKind.VM_CLONE, vm_clone=clone_spec)
    )
    assert cloned.stage == "cloned"

    bad_net_clone = clone_spec.model_copy(update={"network_uuid": uuid4()})
    assert (
        await ops.clone_vm(CommandRequest(**base, kind=CommandKind.VM_CLONE, vm_clone=bad_net_clone))
    ).stage == "not-approved"


def test_enrollment_helpers_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = tmp_path / "enr"
    d.mkdir(mode=0o700)
    enr_mod._record_target(d, "https://b:8444", "sha256:" + "a" * 64)
    with pytest.raises(StateError, match="another endpoint"):
        enr_mod._record_target(d, "https://other:8444", "sha256:" + "a" * 64)

    # Non-EC key triggers StateError
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_bytes = rsa_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    (d / KEY_FILE).write_bytes(pem_bytes)
    with pytest.raises(StateError, match="not an ECDSA"):
        enr_mod._load_or_create_key(d)

    (d / KEY_FILE).unlink()
    ec_key = enr_mod._load_or_create_key(d)
    csr1 = enr_mod._load_or_create_csr(d, ec_key)
    assert enr_mod._load_or_create_csr(d, ec_key) == csr1

    # _post_bootstrap errors: non-https, bad pin, 403, non-JSON, incomplete reply
    with pytest.raises(EnrollmentFailedError, match="https URL"):
        enr_mod._post_bootstrap(BootstrapTarget("http://127.0.0.1:8444", b"x" * 32), "/enroll", payload={})

    class _FakeHTTPS:
        status = 200
        body = b"{}"

        def __init__(self, *_a: object, **_kw: object) -> None:
            def _getpeercert(*, binary_form: bool = False) -> bytes:
                _ = binary_form
                return b"wrong-cert"

            self.sock = SimpleNamespace(getpeercert=_getpeercert)

        def connect(self) -> None:
            return None

        def request(self, *_a: object, **_kw: object) -> None:
            return None

        def getresponse(self) -> SimpleNamespace:
            return SimpleNamespace(status=self.status, read=lambda _n: self.body)

        def close(self) -> None:
            return None

    monkeypatch.setattr(http.client, "HTTPSConnection", _FakeHTTPS)
    with pytest.raises(EnrollmentFailedError, match="pin"):
        enr_mod._post_bootstrap(BootstrapTarget("https://127.0.0.1:8444", b"x" * 32), "/enroll", payload={})

    with pytest.raises(EnrollmentFailedError, match="refused"):
        enr_mod._parse_reply(403, b"{}")
    with pytest.raises(EnrollmentFailedError, match="not JSON"):
        enr_mod._parse_reply(200, b"not-json")
    with pytest.raises(EnrollmentFailedError, match="incomplete"):
        enr_mod._parse_reply(200, b'{"node_id": "1"}')

    # Certificate signed for a different key rejected by _store
    other_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(tz=UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "other")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "other")]))
        .public_key(other_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(other_key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    with pytest.raises(EnrollmentFailedError, match="another key"):
        enr_mod._store(
            d,
            ec_key,
            {
                "node_id": "n",
                "cluster_id": "c",
                "agent_endpoint": "https://a",
                "certificate_chain_pem": pem,
                "client_ca_pem": pem,
            },
        )
    assert enr_mod._parse_pin("sha256:" + "ab" * 32) == bytes.fromhex("ab" * 32)
    _ = ssl


async def test_url_pull_ssrf_redirects_and_mismatches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    small_constraints = up_mod.DownloadConstraints(max_bytes=50, expected_bytes=0)
    with pytest.raises(HTTPException) as exc:
        await up_mod.download_url_to_file("https://example.com/a.img", constraints=small_constraints)
    assert exc.value.status_code == 422

    class _MockTransport(httpx.AsyncBaseTransport):
        def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
            self._handler = handler

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return self._handler(request)

    # Redirect loop -> 502 too many redirects
    loop_tr = _MockTransport(lambda req: httpx.Response(302, headers={"Location": str(req.url)}))
    with pytest.raises(HTTPException) as exc2:
        await up_mod.download_url_to_file(
            "https://example.com/loop.img",
            constraints=up_mod.DownloadConstraints(max_bytes=100),
            transport=loop_tr,
        )
    assert exc2.value.status_code == 502

    # Missing Location / empty body / hash mismatch
    no_loc = _MockTransport(lambda _r: httpx.Response(301))
    with pytest.raises(HTTPException):
        await up_mod.download_url_to_file(
            "https://example.com/x.img",
            constraints=up_mod.DownloadConstraints(max_bytes=100),
            transport=no_loc,
        )

    empty_tr = _MockTransport(lambda _r: httpx.Response(200, content=b""))
    with pytest.raises(HTTPException):
        await up_mod.download_url_to_file(
            "https://example.com/e.img",
            constraints=up_mod.DownloadConstraints(max_bytes=100),
            transport=empty_tr,
        )

    body = b"abc"
    mismatch_tr = _MockTransport(lambda _r: httpx.Response(200, content=body, headers={"Content-Length": "3"}))
    with pytest.raises(HTTPException):
        await up_mod.download_url_to_file(
            "https://example.com/h.img",
            constraints=up_mod.DownloadConstraints(max_bytes=100, expected_bytes=3, expected_sha256="0" * 64),
            transport=mismatch_tr,
        )

    # DNS failure -> 502 & localhost rejected -> 422
    with pytest.raises(HTTPException):
        await up_mod._assert_safe_url("http://localhost/file.iso", resolve_dns=True)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("dns down")))
    with pytest.raises(HTTPException) as dns_exc:
        await up_mod._assert_safe_url("https://bad-host.invalid/file.iso", resolve_dns=True)
    assert dns_exc.value.status_code == 502
    _ = tmp_path


async def test_image_validator_timeout_and_format_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "img.raw"
    src.write_bytes(b"data")

    monkeypatch.setattr(shutil, "which", lambda _n: None)
    with pytest.raises(HTTPException) as exc:
        await iv_mod.validate_local_image(src, tmp_path)
    assert exc.value.status_code == 503

    monkeypatch.setattr(shutil, "which", lambda n: f"/usr/bin/{n}")

    class _HungProc:
        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.sleep(5)
            return b"", b""

        def kill(self) -> None:
            return None

    async def fake_wait_for(coro: object, **kwargs: object) -> object:
        _ = kwargs
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        raise TimeoutError("too slow")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=_HungProc()))
    with monkeypatch.context() as scoped:
        scoped.setattr(asyncio, "wait_for", fake_wait_for)
        with pytest.raises(HTTPException) as to_exc:
            await iv_mod._run_qemu("/usr/bin/qemu-img", tmp_path, "info")
        assert "timed out" in str(to_exc.value.detail)

    with pytest.raises(HTTPException):
        iv_mod._require_plain_format({"format": "vdi"})
    with pytest.raises(HTTPException):
        iv_mod._require_plain_format({"format": "qcow2", "encrypted": True})


async def test_guest_device_errors_events_and_iso_media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    dom_uuid = uuid4()
    await client.define_domain(
        f"<domain type='kvm'><name>qd</name><uuid>{dom_uuid}</uuid>"
        "<memory unit='MiB'>128</memory><vcpu>1</vcpu><os><type>hvm</type></os></domain>"
    )

    svc = GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=True)
    monkeypatch.setattr(client, "trim_domain_filesystems", AsyncMock())
    res_trim = await svc.trim_filesystems(dom_uuid, GuestFstrimSpec(mountpoint=None))
    assert res_trim.completed is True

    monkeypatch.setattr(client, "set_domain_time", AsyncMock())
    res_time = await svc.sync_guest_time(dom_uuid)
    assert res_time.synced_unix_ms > 0

    monkeypatch.setattr(client, "set_domain_guest_vcpus", AsyncMock())
    monkeypatch.setattr(client, "get_domain_guest_vcpus", AsyncMock(return_value={"online": "0"}))
    res_vcpu = await svc.set_guest_vcpus(dom_uuid, GuestVcpuToggleSpec(cpus="1", online=True))
    assert res_vcpu.vm_uuid == dom_uuid

    # Error mappings
    monkeypatch.setattr(client, "trim_domain_filesystems", AsyncMock(side_effect=LibvirtError("unsup", code=74)))
    with pytest.raises(OperationConflictError, match="not configured"):
        await svc.trim_filesystems(dom_uuid, GuestFstrimSpec(mountpoint=None))

    monkeypatch.setattr(client, "freeze_domain_filesystems", AsyncMock(side_effect=LibvirtError("qga off", code=86)))
    with pytest.raises(OperationConflictError, match="not responding"):
        await svc.freeze_filesystems(dom_uuid)

    monkeypatch.setattr(client, "thaw_domain_filesystems", AsyncMock(side_effect=LibvirtError("other", code=1)))
    with pytest.raises(HypervisorError):
        await svc.thaw_filesystems(dom_uuid)

    monkeypatch.setattr(client, "detach_node_device", AsyncMock(side_effect=NoNodeDeviceError("no dev")))
    with pytest.raises(ResourceMissingError):
        await svc.manage_host_device("pci_none", HostDeviceActionSpec(action="detach"))

    monkeypatch.setattr(client, "reset_node_device", AsyncMock(side_effect=NotSupportedError("no reset")))
    with pytest.raises(OperationConflictError):
        await svc.manage_host_device("pci_x", HostDeviceActionSpec(action="reset"))

    with pytest.raises(InvalidOperationError):
        _build_pci_hostdev(HostDeviceAttachSpec(device_type="pci"))

    details = await collect_guest_details(client, await client.lookup_domain(dom_uuid))
    assert details[:5] == (None, None, None, [], None)
    assert details[5] is not None and details[5].online == "0"

    # Events: wait_for_domain_change + wake + _translate_event
    hub = HypervisorEventHub(client)
    woke = asyncio.create_task(hub.wait_for_domain_change(dom_uuid, 5.0))
    try:
        await asyncio.sleep(0.01)
        raw = SimpleNamespace(
            source="domain", kind="lifecycle", uuid=str(dom_uuid), name="qd", lifecycle=(DomainLifecycle.STARTED, 0)
        )
        hub.record_libvirt(raw)  # type: ignore[arg-type]
        await woke
    finally:
        if not woke.done():
            woke.cancel()
        await asyncio.gather(woke, return_exceptions=True)
    assert hub.since(0).events[0].lifecycle == "started"

    # IsoMedia verified_copy mismatch
    pool_uuid = uuid4()
    iso_data = b"ISO-CONTENT"
    cache = ImageCache(tmp_path / "iso-cache")

    async def _chunks() -> object:
        yield iso_data

    await cache.store(hashlib.sha256(iso_data).hexdigest(), len(iso_data), _chunks())  # type: ignore[arg-type]
    iso_svc = IsoMedia(client, frozenset({pool_uuid}), cache)
    monkeypatch.setattr(
        client,
        "download_pool_volume",
        AsyncMock(return_value=SimpleNamespace(read=AsyncMock(side_effect=[b"WRONG", b""]), close=AsyncMock())),
    )
    iso_src = IsoSource(iso_id=uuid4(), sha256=hashlib.sha256(iso_data).hexdigest(), file_bytes=len(iso_data))
    assert await iso_svc._verified_copy(pool_uuid, "x.iso", iso_src) is False
    _ = (ConfigureSpec, InvalidArgumentError, NoDomainError)
