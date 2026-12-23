"""
Coverage for mTLS RPC mixins (infra, volume, guest, transport, and streaming helpers) in ``integrations.agent``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from tls_servers import serving
from websockets.exceptions import WebSocketException

from virtbyte_backend.domain.storage_transfer import UploadStream
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress, RpcRequest, RpcResponse, TlsIdentity
from virtbyte_backend.integrations.agent.transport import check_stream_status, error_summary, verify_channel
from virtbyte_contracts.agent import (
    BONDS_PATH,
    DISK_IO_TUNE_PATH,
    DISK_RECLAIM_PATH,
    FLOATING_IPS_PATH,
    GUEST_AGENT_PATH,
    HOST_DEVICES_PATH,
    HOST_EVACUATE_PATH,
    HOST_FENCE_PATH,
    HOST_MIGRATION_PREPARE_PATH,
    HOST_PATCH_PATH,
    NETWORKS_PATH,
    OVA_PATH,
    SCREENSHOT_PATH,
    SECURITY_GROUPS_PATH,
    STORAGE_POOLS_PATH,
    STORAGE_SOURCES_PATH,
)
from virtbyte_contracts.console import ConsoleGrant
from virtbyte_contracts.guest_device import (
    GuestFstrimSpec,
    GuestPasswordSpec,
    GuestSshKeysSpec,
    GuestVcpuToggleSpec,
    HostDeviceActionSpec,
    HostDeviceAttachSpec,
    NicSecurityBindSpec,
)
from virtbyte_contracts.host_lifecycle import HostEvacuateRequest, HostPatchApplySpec
from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    SecurityGroupSpec,
    SecurityRuleSpec,
    VirtualNetworkCreateSpec,
)
from virtbyte_contracts.resilience import HostFenceRequest, MigrationPrepareSpec
from virtbyte_contracts.storage import (
    DiskIoTuneSpec,
    DiskReclaimSpec,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
    VolumeCloneSpec,
    VolumeCreateSpec,
    VolumeResizeSpec,
    VolumeUploadSpec,
)


def _pin_of(pki: Path) -> bytes:
    cert = x509.load_pem_x509_certificate((pki / "agent.crt").read_bytes())
    return cert.fingerprint(hashes.SHA256())


def _client(pki: Path) -> AgentClient:
    return AgentClient(TlsIdentity(pki / "ca.crt", pki / "backend.crt", pki / "backend.key"))


async def test_infra_volume_and_guest_rpc_methods(pki: Path) -> None:
    net_id, pool_id, vm_uuid, export_id = uuid4(), uuid4(), uuid4(), uuid4()
    app = FastAPI()

    @app.post(NETWORKS_PATH)
    async def def_net() -> JSONResponse:
        return JSONResponse({"network_uuid": str(net_id), "name": "net0", "active": True})

    @app.delete(f"{NETWORKS_PATH}/{{nid}}")
    async def del_net() -> Response:
        return Response(status_code=204)

    @app.post(SECURITY_GROUPS_PATH)
    @app.delete(f"{SECURITY_GROUPS_PATH}/{{name}}")
    @app.delete(f"{BONDS_PATH}/{{name}}")
    @app.post(FLOATING_IPS_PATH)
    @app.delete(f"{STORAGE_POOLS_PATH}/{{pid}}")
    @app.delete(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/{{vname}}")
    @app.delete(f"{OVA_PATH}/{{oid}}")
    @app.put(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/ssh-keys")
    @app.put(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/password")
    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/host-devices/attach")
    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/host-devices/detach")
    @app.put(f"{GUEST_AGENT_PATH}/{{vid}}/nic-security")
    async def no_content() -> Response:
        return Response(status_code=204)

    @app.post(BONDS_PATH)
    async def def_bond() -> JSONResponse:
        return JSONResponse({"name": "bond0", "mode": "802.3ad", "members": ["eth0", "eth1"], "active": True})

    @app.post(STORAGE_POOLS_PATH)
    @app.post(f"{STORAGE_POOLS_PATH}/{{pid}}/refresh")
    async def def_pool() -> JSONResponse:
        return JSONResponse(
            {
                "uuid": str(pool_id),
                "name": "p0",
                "pool_type": "dir",
                "target_path": "/var/lib/libvirt/images",
                "state": "active",
                "capacity_bytes": 1000,
                "allocation_bytes": 100,
                "available_bytes": 900,
            }
        )

    @app.get(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes")
    async def list_vols() -> JSONResponse:
        return JSONResponse([{"name": "v0.qcow2", "capacity_bytes": 1024, "allocation_bytes": 512}])

    @app.post(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes")
    @app.post(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/clone")
    @app.patch(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/{{vname}}")
    async def vol_entry() -> JSONResponse:
        return JSONResponse({"name": "v0.qcow2", "capacity_bytes": 1024, "allocation_bytes": 512})

    @app.put(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/{{vname}}/content")
    @app.post(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/pull")
    async def vol_upload(request: Request) -> JSONResponse:
        _ = await request.body()
        return JSONResponse(
            {
                "volume": {"name": "v0.iso", "capacity_bytes": 4, "allocation_bytes": 4},
                "sha256": "a" * 64,
                "file_bytes": 4,
                "virtual_bytes": 4,
                "source_format": "raw",
            }
        )

    @app.get(f"{STORAGE_POOLS_PATH}/{{pid}}/volumes/{{vname}}/content")
    async def vol_stream() -> StreamingResponse:
        async def chunks() -> AsyncIterator[bytes]:
            yield b"chunk1"
            yield b"chunk2"

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    @app.post(f"{STORAGE_POOLS_PATH}/{{pid}}/ova/import")
    async def ova_import(request: Request) -> JSONResponse:
        _ = await request.body()
        return JSONResponse(
            {
                "vm_name": "vm1",
                "vcpus": 2,
                "memory_mib": 512,
                "disk_filename": "disk.vmdk",
                "upload": {
                    "volume": {"name": "vm1.qcow2", "capacity_bytes": 1024, "allocation_bytes": 512},
                    "sha256": "b" * 64,
                    "file_bytes": 512,
                    "virtual_bytes": 1024,
                    "source_format": "qcow2",
                },
            }
        )

    @app.get(f"{OVA_PATH}/{{oid}}")
    async def read_ova() -> Response:
        return Response(content=b"OVA-BYTES", media_type="application/x-tar")

    @app.post(f"{STORAGE_SOURCES_PATH}/discover")
    async def discover_src() -> JSONResponse:
        return JSONResponse([{"pool_type": "netfs", "source_host": "nas", "source_path": "/export", "summary": "nfs"}])

    @app.put(DISK_IO_TUNE_PATH)
    async def io_tune() -> JSONResponse:
        return JSONResponse(
            {
                "device_target": "vda",
                "read_iops_sec": 100,
                "write_iops_sec": 0,
                "read_bytes_sec": 0,
                "write_bytes_sec": 0,
                "applied_live": False,
            }
        )

    @app.post(DISK_RECLAIM_PATH)
    async def disk_reclaim() -> JSONResponse:
        return JSONResponse({"libvirt_uuid": str(vm_uuid), "mount_point": None, "trimmed": True, "detail": "ok"})

    @app.post(HOST_EVACUATE_PATH)
    async def evacuate() -> JSONResponse:
        return JSONResponse({"drained_vms": [], "remaining_running": [], "maintenance_ready": True})

    @app.get(HOST_PATCH_PATH)
    async def get_patches() -> JSONResponse:
        return JSONResponse(
            {
                "kernel_release": "6.8",
                "driver": "QEMU",
                "libvirt_version": 10,
                "hypervisor_version": 8,
                "reboot_required": False,
            }
        )

    @app.post(HOST_PATCH_PATH)
    async def apply_patches() -> JSONResponse:
        return JSONResponse(
            {
                "stage": "verify",
                "status": "ok",
                "kernel_release": "6.8",
                "libvirt_version": 10,
                "hypervisor_version": 8,
                "reboot_required": False,
                "message": "ok",
            }
        )

    @app.post(HOST_MIGRATION_PREPARE_PATH)
    async def prep_mig() -> JSONResponse:
        return JSONResponse(
            {
                "ready": True,
                "target_uri": "qemu+tcp://h2/system",
                "cpu_compatible": True,
                "shared_pools_verified": [],
            }
        )

    @app.post(HOST_FENCE_PATH)
    async def fence() -> JSONResponse:
        return JSONResponse({"fenced": True, "mode": "shutdown", "stopped_vms": [], "message": "ok"})

    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/freeze")
    async def qga_freeze() -> JSONResponse:
        return JSONResponse({"vm_uuid": str(vm_uuid), "action": "freeze", "filesystem_count": 1})

    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/thaw")
    async def qga_thaw() -> JSONResponse:
        return JSONResponse({"vm_uuid": str(vm_uuid), "action": "thaw", "filesystem_count": 1})

    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/fstrim")
    async def qga_trim() -> JSONResponse:
        return JSONResponse({"vm_uuid": str(vm_uuid), "completed": True})

    @app.post(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/time-sync")
    async def qga_time() -> JSONResponse:
        return JSONResponse({"vm_uuid": str(vm_uuid), "synced_unix_ms": 123456})

    @app.put(f"{GUEST_AGENT_PATH}/{{vid}}/guest-agent/vcpus")
    async def qga_vcpus() -> JSONResponse:
        return JSONResponse({"vm_uuid": str(vm_uuid), "vcpus": {"online": "0", "offlinable": None}})

    @app.get(HOST_DEVICES_PATH)
    async def list_hdev() -> JSONResponse:
        return JSONResponse([{"name": "pci_0", "capability": "pci"}])

    @app.post(f"{HOST_DEVICES_PATH}/{{name}}/action")
    async def act_hdev() -> JSONResponse:
        return JSONResponse({"device_name": "pci_0", "action": "detach", "completed": True})

    @app.get(f"{SCREENSHOT_PATH}/{{vid}}/screenshot")
    async def screenshot() -> Response:
        return Response(content=b"\x89PNG\r\n", media_type="image/png; charset=binary")

    async with AsyncExitStack() as stack:
        url = await stack.enter_async_context(
            serving(app, certificate=pki / "agent.crt", key=pki / "agent.key", client_ca=pki / "ca.crt")
        )
        pin = _pin_of(pki)
        addr = AgentAddress(url, pin)
        client = _client(pki)
        stack.push_async_callback(client.aclose)

        # Infra mixin
        assert (await client.define_network(url, pin=pin, spec=VirtualNetworkCreateSpec(name="net0"))).name == "net0"
        await client.delete_network(url, pin=pin, network_uuid=net_id)
        await client.define_security_group(
            url, pin=pin, spec=SecurityGroupSpec(name="sg0", rules=[SecurityRuleSpec(direction="in", action="accept")])
        )
        await client.delete_security_group(url, pin=pin, name="sg0")
        assert (
            await client.define_bond(url, pin=pin, spec=HostBondCreateSpec(name="bond0", members=["eth0", "eth1"]))
        ).active
        await client.delete_bond(url, pin=pin, name="bond0")
        await client.sync_floating_ip(
            url,
            pin=pin,
            spec=FloatingIpSyncSpec(
                allocation_id=uuid4(), floating_ip="203.0.113.1", action="bind", mac="52:54:00:00:00:01"
            ),
        )
        assert (
            await client.define_storage_pool(
                url, pin=pin, spec=StoragePoolCreateSpec(name="p0", pool_type="dir", target_path="/tmp/p0")
            )
        ).uuid == pool_id
        assert (await client.refresh_storage_pool(url, pin=pin, pool_uuid=pool_id)).uuid == pool_id
        assert len(await client.list_pool_volumes(url, pin=pin, pool_uuid=pool_id)) == 1
        await client.create_pool_volume(
            url, pin=pin, pool_uuid=pool_id, spec=VolumeCreateSpec(name="v0.qcow2", capacity_bytes=1024)
        )
        await client.delete_pool_volume(addr, pool_uuid=pool_id, volume_name="v0.qcow2", wipe=True)
        await client.delete_storage_pool(url, pin=pin, pool_uuid=pool_id)

        # Volume mixin
        async def _up_chunks() -> AsyncIterator[bytes]:
            yield b"ABCD"

        up = await client.upload_pool_volume_content(
            addr,
            VolumeUploadSpec(
                pool_uuid=pool_id,
                volume_name="v0.iso",
                declared_length=4,
                fmt="raw",
                validate_image=False,
                expected_sha256="a" * 64,
            ),
            _up_chunks(),
        )
        assert up.file_bytes == 4
        dl = await client.open_pool_volume_stream(url, pin=pin, pool_uuid=pool_id, volume_name="v0.iso")
        assert b"".join([c async for c in dl]) == b"chunk1chunk2"
        await client.clone_pool_volume(
            url,
            pin=pin,
            pool_uuid=pool_id,
            spec=VolumeCloneSpec(source_volume_name="v0.qcow2", target_volume_name="v1.qcow2"),
        )
        await client.resize_pool_volume(
            addr, pool_uuid=pool_id, volume_name="v0.qcow2", spec=VolumeResizeSpec(capacity_bytes=2048)
        )
        await client.pull_pool_volume_from_url(
            url,
            pin=pin,
            pool_uuid=pool_id,
            spec=PoolUrlPullSpec(source_url="https://example.com/a.iso", volume_name="a.iso"),
        )
        ova_res = await client.import_ova_to_pool(
            addr, pool_uuid=pool_id, stream=UploadStream(declared_bytes=4, chunks=_up_chunks()), volume_name="vm1.qcow2"
        )
        assert ova_res.vm_name == "vm1"

        assert await client.read_ova_export(url, pin=pin, export_id=export_id) == b"OVA-BYTES"
        ova_stream = await client.open_ova_export_stream(url, pin=pin, export_id=export_id)
        assert isinstance(b"".join([c async for c in ova_stream]), bytes)
        await client.delete_ova_export(url, pin=pin, export_id=export_id)
        await client.discover_storage_sources(
            url, pin=pin, spec=StorageSourceDiscoverSpec(pool_type="netfs", source_host="nas")
        )
        await client.apply_disk_io_tune(
            url, pin=pin, spec=DiskIoTuneSpec(libvirt_uuid=vm_uuid, device_target="vda", read_iops_sec=100)
        )
        await client.reclaim_disk_filesystems(url, pin=pin, spec=DiskReclaimSpec(libvirt_uuid=vm_uuid))
        await client.evacuate_host(url, pin=pin, spec=HostEvacuateRequest())
        assert (await client.get_host_patches(url, pin=pin)).driver == "QEMU"
        assert (await client.apply_host_patches(url, pin=pin, spec=HostPatchApplySpec())).stage == "verify"
        assert (
            await client.prepare_migration(
                url,
                pin=pin,
                spec=MigrationPrepareSpec(
                    vm_id=uuid4(),
                    libvirt_uuid=vm_uuid,
                    vm_name="vm1",
                    source_node_id=uuid4(),
                    source_endpoint="https://h1:8443",
                    required_pool_uuids=[pool_id],
                ),
            )
        ).ready
        assert (await client.fence_host(url, pin=pin, request=HostFenceRequest(reason="maint"))).fenced

        # Guest mixin
        assert (await client.freeze_guest(url, pin=pin, vm_uuid=vm_uuid)).action == "freeze"
        assert (await client.thaw_guest(url, pin=pin, vm_uuid=vm_uuid)).action == "thaw"
        await client.trim_guest_filesystems(url, pin=pin, vm_uuid=vm_uuid, spec=GuestFstrimSpec(mountpoint=None))
        await client.sync_guest_time(url, pin=pin, vm_uuid=vm_uuid)
        await client.set_guest_vcpus(url, pin=pin, vm_uuid=vm_uuid, spec=GuestVcpuToggleSpec(cpus="0", online=True))
        await client.set_guest_ssh_keys(
            url, pin=pin, vm_uuid=vm_uuid, spec=GuestSshKeysSpec(username="u", keys=["ssh-ed25519 A"])
        )
        await client.set_guest_password(
            url, pin=pin, vm_uuid=vm_uuid, spec=GuestPasswordSpec(username="u", password="secret-password")
        )
        assert len(await client.list_host_devices(url, pin=pin, capability="pci")) == 1
        await client.manage_host_device(url, pin=pin, device_name="pci_0", spec=HostDeviceActionSpec(action="detach"))
        pci_spec = HostDeviceAttachSpec(
            device_type="pci", pci_domain="0x0000", pci_bus="0x00", pci_slot="0x01", pci_function="0x0"
        )
        await client.attach_domain_host_device(url, pin=pin, vm_uuid=vm_uuid, spec=pci_spec)
        await client.detach_domain_host_device(url, pin=pin, vm_uuid=vm_uuid, spec=pci_spec)
        await client.bind_nic_security_group(
            url, pin=pin, vm_uuid=vm_uuid, spec=NicSecurityBindSpec(mac_address="52:54:00:00:00:01")
        )
        shot, ctype = await client.vm_screenshot(url, pin=pin, vm_uuid=vm_uuid)
        assert shot.startswith(b"\x89PNG") and ctype == "image/png"


async def test_agent_base_and_transport_error_paths(pki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()

    @app.get("/bad-json")
    async def bad_json() -> Response:
        return Response(content=b"not-json", media_type="application/json")

    @app.get("/huge")
    async def huge() -> Response:
        return Response(content=b"x" * 32, media_type="application/json")

    @app.get("/stream-err")
    async def stream_err() -> Response:
        return Response(content=b'{"detail": "missing item"}', status_code=404, media_type="application/json")

    @app.get("/empty-stream")
    async def empty_stream() -> Response:
        return Response(content=b"", status_code=422)

    async with AsyncExitStack() as stack:
        url = await stack.enter_async_context(
            serving(app, certificate=pki / "agent.crt", key=pki / "agent.key", client_ca=pki / "ca.crt")
        )
        pin = _pin_of(pki)
        addr = AgentAddress(url, pin)
        client = _client(pki)
        stack.push_async_callback(client.aclose)

        # Oversized single model response & invalid JSON list/model
        with pytest.raises(AgentError, match="too large"):
            await client._request_model(
                addr, RpcRequest("GET", "/huge"), RpcResponse(PoolUrlPullSpec, "pull", max_bytes=4)
            )
        with pytest.raises(AgentError, match="invalid pull"):
            await client._request_model(addr, RpcRequest("GET", "/bad-json"), RpcResponse(PoolUrlPullSpec, "pull"))
        with pytest.raises(AgentError, match="invalid list"):
            await client._request_list(addr, RpcRequest("GET", "/bad-json"), RpcResponse(list[PoolUrlPullSpec], "list"))
        with pytest.raises(AgentError, match="HTTP 404"):
            await client._open_stream(url, pin, "/stream-err", error_prefix="stream failed")

        # Websocket channel refusal + error_summary variants
        async def bad_connect(*_a: object, **_kw: object) -> object:
            raise WebSocketException("ws down")

        monkeypatch.setattr("virtbyte_backend.integrations.agent.base.connect", bad_connect)
        grant = ConsoleGrant(
            session_id=uuid4(),
            node_id=uuid4(),
            project_id=uuid4(),
            vm_id=uuid4(),
            libvirt_uuid=uuid4(),
            generation=1,
            expires_unix_ms=9_999_999_999_999,
        )
        with pytest.raises(AgentError, match="console request failed"):
            async with client.console(url, pin=pin, grant=grant):
                pass

    req = httpx.Request("GET", "https://h")
    assert "did not respond" in error_summary(httpx.ReadTimeout("slow", request=req))
    assert "secure connection" in error_summary(httpx.ConnectError("tls err", request=req))
    assert "communication with the agent" in error_summary(httpx.HTTPError("other"))
    assert "HTTP 502" in error_summary(
        httpx.HTTPStatusError("502", request=req, response=httpx.Response(502, request=req))
    )

    # verify_channel invalid answer branch
    def _none_cert(*, binary_form: bool = False) -> None:
        _ = binary_form
        return

    fake_chan = SimpleNamespace(
        transport=SimpleNamespace(get_extra_info=lambda _k: SimpleNamespace(getpeercert=_none_cert)),
        send=AsyncMock(),
        recv=AsyncMock(return_value="bad"),
    )
    with pytest.raises(AgentError, match="does not match its pin"):
        await verify_channel(fake_chan, b"x" * 32, grant)  # type: ignore[arg-type]
    _ = check_stream_status
