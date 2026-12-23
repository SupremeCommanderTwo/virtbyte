"""
End-to-end tests against a real unprivileged ``libvirtd`` (``qemu:///session``) and QEMU/KVM.

Every request crosses the real HTTP/WebSocket backend, durable TaskEngine, mTLS enrolled
agent, and real ``libvirtd`` daemon without fake libvirt transports or fake VNC servers.
"""

import asyncio
import os
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from console_support import browser_cookies, serving_plain
from harness import LocalBackend, local_settings, running_local_backend
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.xml.domain.devices.common import DeviceBoot
from libvirtpy.xml.domain.devices.disk import FileDisk, NetworkDisk
from tls_servers import free_port, serving
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError, InvalidStatus
from websockets.typing import Origin

from virtbyte_agent.collectors.hypervisor import kvm_supported
from virtbyte_agent.domain.hardware import ISO_TARGET
from virtbyte_agent.security.state import load_identity
from virtbyte_agent.server import build_app
from virtbyte_agent.services.enrollment import enroll
from virtbyte_agent.settings import AgentSettings
from virtbyte_backend.main import create_bootstrap_app
from virtbyte_backend.models import DEFAULT_PROJECT_ID
from virtbyte_contracts.browser_media import MediaRange, MediaStatus

LIBVIRTD_PATH = shutil.which("libvirtd")
QEMU_PATH = shutil.which("qemu-system-x86_64")

pytestmark = pytest.mark.skipif(
    LIBVIRTD_PATH is None or QEMU_PATH is None,
    reason="real libvirtd and qemu-system-x86_64 are required",
)

TOKEN_BASE = "/api/v1/clusters"
PROJECT_BASE = f"/api/v1/projects/{DEFAULT_PROJECT_ID}"
ORIGIN = "http://localhost:8000"


@dataclass
class RealHost:
    """
    An isolated unprivileged ``libvirtd`` session with one dir pool and one bridge network.
    """

    client: AsyncLibvirtClient
    pool_dir: Path
    pool_uuid: UUID
    network_uuid: UUID
    kvm_supported: bool


@dataclass
class RealChain:
    """
    A live backend, enrolled mTLS agent, and real ``libvirtd`` session wired together.
    """

    backend: LocalBackend
    backend_url: str
    host: RealHost
    node_id: UUID
    pool_id: UUID
    network_id: UUID
    backup_dir: Path

    async def poll(self) -> None:
        """
        Collect one fresh observation from the real mTLS agent.
        """
        await self.backend.services.collector.poll_once()

    async def settle(self) -> None:
        """
        Drive queued durable tasks until none remain active for the test VM actions.
        """
        await self.backend.services.engine.run_once()


def key() -> dict[str, str]:
    """
    Return a fresh ``Idempotency-Key`` header.
    """
    return {"Idempotency-Key": str(uuid4())}


async def _wait_for_socket(sock: Path) -> None:
    """
    Wait until ``libvirtd`` has created its UNIX domain socket.

    :param sock: expected ``libvirt-sock`` path.
    """
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if await asyncio.to_thread(sock.exists):
            return
        await asyncio.sleep(0.05)
    raise TimeoutError(f"libvirtd did not create {sock}")


@pytest.fixture
async def real_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RealHost]:
    """
    Start an isolated unprivileged ``libvirtd`` daemon and define one pool and one network.

    :param tmp_path: pytest temporary directory for sockets, state, and storage pool.
    :param monkeypatch: sets ``XDG_RUNTIME_DIR`` for the test's ``qemu:///session`` client.
    """
    assert LIBVIRTD_PATH is not None
    # Keep libvirt UNIX socket paths (including QEMU monitor sockets) well under Linux's 108-byte sun_path limit.
    with tempfile.TemporaryDirectory(prefix="vb-", dir="/tmp") as short_dir:
        root = Path(short_dir)
        cfg_dir = root / "c"
        cache_dir = root / "k"
        run_dir = root / "r"
        pool_dir = tmp_path / "pool"
        for directory in (cfg_dir, cache_dir, pool_dir):
            directory.mkdir(parents=True)
        run_dir.mkdir(mode=0o700)

        env = os.environ.copy()
        env["HOME"] = str(root)
        env["XDG_CONFIG_HOME"] = str(cfg_dir)
        env["XDG_CACHE_HOME"] = str(cache_dir)
        env["XDG_RUNTIME_DIR"] = str(run_dir)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(run_dir))

        log_handle = await asyncio.to_thread((tmp_path / "libvirtd.log").open, "w", encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            LIBVIRTD_PATH,
            "--timeout=120",
            env=env,
            stdout=log_handle,
            stderr=asyncio.subprocess.STDOUT,
        )
        client: AsyncLibvirtClient | None = None
        try:
            await _wait_for_socket(run_dir / "libvirt" / "libvirt-sock")
            client = await AsyncLibvirtClient.open("qemu:///session", reconnect=False)

            pool = await client.define_pool(
                f"<pool type='dir'><name>images</name><target><path>{pool_dir}</path></target></pool>"
            )
            await client.start_pool(pool)
            network = await client.define_network(
                "<network><name>br-lo</name><forward mode='bridge'/><bridge name='lo'/></network>"
            )
            await client.start_network(network)

            kvm_is_supported = await kvm_supported(client)
            yield RealHost(
                client=client,
                pool_dir=pool_dir,
                pool_uuid=UUID(str(pool.uuid)),
                network_uuid=UUID(str(network.uuid)),
                kvm_supported=kvm_is_supported,
            )
        finally:
            try:
                if client is not None:
                    try:
                        for domain in await client.list_domains():
                            if await client.is_domain_active(domain):
                                await client.destroy_domain(domain)
                            for snap in await client.list_domain_snapshots(domain):
                                await client.delete_domain_snapshot(domain, snap)
                            await client.undefine_domain(domain)
                    finally:
                        await client.close()
            finally:
                try:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 5.0)
                    except TimeoutError:
                        proc.kill()
                        await proc.wait()
                finally:
                    await asyncio.to_thread(log_handle.close)


@asynccontextmanager
async def real_chain(
    database_url: str,
    pki: Path,
    tmp_path: Path,
    real_host: RealHost,
    *,
    browser_iso: bool = False,
) -> AsyncIterator[RealChain]:
    """
    Boot a local-mode backend, enroll an mTLS agent wired to ``real_host``, and serve both.

    :param database_url: per-test PostgreSQL database URL.
    :param pki: test PKI directory.
    :param tmp_path: temporary directory for agent state and backups.
    :param real_host: running ``libvirtd`` host fixture.
    :param browser_iso: enable transient media on the test host.
    """
    bootstrap_port = free_port()
    agent_port = free_port()
    state_dir = tmp_path / "agent-state"
    backup_dir = tmp_path / "backups"
    ova_dir = tmp_path / "ovas"
    backup_dir.mkdir()
    ova_dir.mkdir()

    settings = local_settings(
        database_url,
        node_issuer_cert=pki / "issuer.crt",
        node_issuer_key=pki / "issuer.key",
        agent_client_ca=pki / "ca.crt",
        enrollment_cert=pki / "enrollment.crt",
        enrollment_key=pki / "enrollment.key",
        node_ca=pki / "ca.crt",
        agent_client_cert=pki / "backend.crt",
        agent_client_key=pki / "backend.key",
        enrollment_local_url=f"https://127.0.0.1:{bootstrap_port}",
        agent_local_url=f"https://127.0.0.1:{agent_port}",
        provision_requires_kvm=real_host.kvm_supported,
    )

    async with AsyncExitStack() as stack:
        backend = await stack.enter_async_context(running_local_backend(settings))
        bootstrap = create_bootstrap_app(settings, clock=backend.clock)
        bootstrap_url = await stack.enter_async_context(
            serving(bootstrap, certificate=pki / "enrollment.crt", key=pki / "enrollment.key", port=bootstrap_port)
        )
        backend_url = await stack.enter_async_context(serving_plain(backend))

        clusters = (await backend.browser.get(TOKEN_BASE)).json()["items"]
        cluster_id = clusters[0]["id"]
        invite = await backend.post(f"{TOKEN_BASE}/{cluster_id}/enrollments", {"name": "real-kvm", "kind": "local"})
        assert invite.status_code == 201, invite.text
        invitation = invite.json()

        enrolled = await asyncio.to_thread(
            enroll,
            endpoint=bootstrap_url,
            pin=str(invitation["server_pin"]),
            state_dir=state_dir,
            token=str(invitation["token"]),
        )
        node_id = UUID(enrolled.node_id)
        identity = load_identity(state_dir)
        assert identity is not None

        agent_settings = AgentSettings(
            libvirt_uri="qemu:///session",
            host="127.0.0.1",
            port=agent_port,
            state_dir=state_dir,
            allow_vm_actions=True,
            allow_provisioning=True,
            allow_force_stop=True,
            allow_console=True,
            allow_online_ops=browser_iso,
            allow_browser_iso=browser_iso,
            allow_snapshots=True,
            allow_backups=True,
            backup_dir=backup_dir,
            ova_dir=ova_dir,
            allow_vm_deletion=True,
            allow_retained_cleanup=True,
            require_kvm=real_host.kvm_supported,
            approved_storage_pools=[real_host.pool_uuid],
            approved_networks=[real_host.network_uuid],
            node_id=node_id,
        )
        agent_app = build_app(agent_settings)
        await stack.enter_async_context(
            serving(
                agent_app,
                certificate=identity.certificate,
                key=identity.key,
                client_ca=identity.client_ca,
                port=agent_port,
            )
        )
        # Release the backend's pooled TLS connections before the agent listener shuts down.
        stack.push_async_callback(backend.services.agents.aclose)

        await backend.services.collector.poll_once()
        node_detail = (await backend.browser.get(f"/api/v1/nodes/{node_id}")).json()
        assert node_detail["connection_error"] is None, node_detail
        if node_detail["hypervisor_error"] is not None:
            log_text = (tmp_path / "libvirtd.log").read_text(encoding="utf-8")
            pytest.fail(f"hypervisor_error={node_detail['hypervisor_error']}\nlibvirtd.log:\n{log_text}")
        pools = (await backend.browser.get(f"/api/v1/storage/pools?node_id={node_id}")).json()["items"]
        networks = (await backend.browser.get(f"/api/v1/networks?node_id={node_id}")).json()["items"]
        assert len(pools) == 1, node_detail
        assert len(networks) == 1, node_detail

        yield RealChain(
            backend=backend,
            backend_url=backend_url,
            host=real_host,
            node_id=node_id,
            pool_id=UUID(pools[0]["id"]),
            network_id=UUID(networks[0]["id"]),
            backup_dir=backup_dir,
        )


async def test_real_libvirt_provision_configure_snapshot_backup_and_retain_cleanup(
    database_url: str,
    pki: Path,
    tmp_path: Path,
    real_host: RealHost,
) -> None:
    """
    Exercise real libvirtd across discovery, provisioning, cloud-init ISO, configure, snapshots, backups, and delete.

    :param database_url: per-test PostgreSQL URL.
    :param pki: development PKI directory.
    :param tmp_path: temporary working directory.
    :param real_host: isolated ``libvirtd`` host.
    """
    async with real_chain(database_url, pki, tmp_path, real_host) as chain:
        node = (await chain.backend.browser.get(f"/api/v1/nodes/{chain.node_id}")).json()
        assert node["summary"]["status"] == "online"
        assert node["connection_error"] is None

        body: dict[str, object] = {
            "name": "e2e-real-vm",
            "vcpus": 1,
            "memory_mib": 256,
            "disk_gib": 1,
            "storage_pool_id": str(chain.pool_id),
            "network_id": str(chain.network_id),
            "data_disks": [{"size_gib": 1}],
        }

        queued = await chain.backend.post(f"{PROJECT_BASE}/provision", body, headers=key())
        assert queued.status_code == 202, queued.text
        vm_id = UUID(queued.json()["vm_id"])

        await chain.settle()
        await chain.poll()

        vm = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        assert vm["observed_state"] == "stopped"
        libvirt_uuid = UUID(vm["libvirt_uuid"])

        domain = await real_host.client.lookup_domain(libvirt_uuid)
        assert domain.name == "e2e-real-vm"
        assert (real_host.pool_dir / f"virtbyte-{vm_id}-root.qcow2").is_file()
        assert (real_host.pool_dir / f"virtbyte-{vm_id}-data1.qcow2").is_file()

        reconfigured = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/configure",
            {"expected_generation": vm["generation"], "vcpus": 2, "memory_mib": 512},
            headers=key(),
        )
        assert reconfigured.status_code == 202, reconfigured.text
        await chain.settle()
        await chain.poll()

        updated_domain = await real_host.client.lookup_domain(libvirt_uuid)
        assert updated_domain.vcpu is not None and updated_domain.vcpu.value == 2

        snap_req = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/snapshots",
            {"name": "pre-patch", "description": "real libvirt snapshot", "expected_generation": vm["generation"] + 1},
            headers=key(),
        )
        assert snap_req.status_code == 202, snap_req.text
        snap_id = snap_req.json()["snapshot_id"]
        await chain.settle()

        snaps = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}/snapshots")).json()
        assert len(snaps) == 1
        assert snaps[0]["state"] == "READY"
        assert len(await real_host.client.list_domain_snapshots(updated_domain)) == 1

        vm_after_snap = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        reverted = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/snapshots/{snap_id}/revert",
            {"confirmation_name": "pre-patch", "expected_generation": vm_after_snap["generation"]},
            headers=key(),
        )
        assert reverted.status_code == 202, reverted.text
        await chain.settle()

        vm_after_revert = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        deleted_snap = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/snapshots/{snap_id}/delete",
            {"expected_generation": vm_after_revert["generation"]},
            headers=key(),
        )
        assert deleted_snap.status_code == 202, deleted_snap.text
        await chain.settle()
        assert await real_host.client.list_domain_snapshots(updated_domain) == []

        vm_before_backup = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        backup_req = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/backups",
            {"name": "nightly-real", "expected_generation": vm_before_backup["generation"]},
            headers=key(),
        )
        assert backup_req.status_code == 202, backup_req.text
        backup_id = backup_req.json()["backup_id"]
        await chain.settle()

        backups = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}/backups")).json()
        assert len(backups) == 1
        assert backups[0]["state"] == "READY"
        assert backups[0]["checksums"]
        assert (chain.backup_dir / backup_id).is_dir()

        vm_before_restore = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        restore_req = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/backups/{backup_id}/restore",
            {"confirmation_name": "nightly-real", "expected_generation": vm_before_restore["generation"]},
            headers=key(),
        )
        assert restore_req.status_code == 202, restore_req.text
        await chain.settle()

        vm_before_del_backup = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        del_backup = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/backups/{backup_id}/delete",
            {"expected_generation": vm_before_del_backup["generation"]},
            headers=key(),
        )
        assert del_backup.status_code == 202, del_backup.text
        await chain.settle()
        assert not (chain.backup_dir / backup_id).exists()

        vm_before_delete = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        deleted = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/delete",
            {
                "confirmation_name": "e2e-real-vm",
                "disks": "retain",
                "expected_generation": vm_before_delete["generation"],
            },
            headers=key(),
        )
        assert deleted.status_code == 202, deleted.text
        await chain.settle()

        disks = (await chain.backend.browser.get(f"{PROJECT_BASE}/disks")).json()["items"]
        assert len(disks) == 2
        assert all(disk["state"] == "RETAINED" for disk in disks)
        assert (real_host.pool_dir / f"virtbyte-{vm_id}-root.qcow2").is_file()

        vm_tombstone = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        cleanup = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/retained-disks/cleanup",
            {"confirmation_name": "e2e-real-vm", "expected_generation": vm_tombstone["generation"]},
            headers=key(),
        )
        assert cleanup.status_code == 202, cleanup.text
        await chain.settle()

        assert not (real_host.pool_dir / f"virtbyte-{vm_id}-root.qcow2").exists()
        assert not (real_host.pool_dir / f"virtbyte-{vm_id}-data1.qcow2").exists()


async def test_real_libvirt_adopt_running_guest_vnc_console_and_start(
    database_url: str,
    pki: Path,
    tmp_path: Path,
    real_host: RealHost,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Adopt a live QEMU/KVM guest, stream real RFB handshake from QEMU VNC over mTLS relay, then force-stop it.

    :param database_url: per-test PostgreSQL URL.
    :param pki: development PKI directory.
    :param tmp_path: temporary working directory.
    :param real_host: isolated ``libvirtd`` host.
    :param monkeypatch: Accelerate periodic console authorization checks.
    """
    from virtbyte_backend.services import console_relay

    monkeypatch.setattr(console_relay, "RECHECK_SECONDS", 0.1)
    async with real_chain(database_url, pki, tmp_path, real_host) as chain:
        pool = await real_host.client.lookup_pool(real_host.pool_uuid)
        vol = await real_host.client.create_pool_volume(
            pool,
            "<volume><name>adopted-root.qcow2</name><capacity unit='MiB'>16</capacity>"
            "<target><format type='qcow2'/></target></volume>",
        )
        vol_path = await real_host.client.get_pool_volume_path(pool, vol)
        guest_uuid = uuid4()
        domain_type = "kvm" if real_host.kvm_supported else "qemu"
        domain = await real_host.client.define_domain(
            f"<domain type='{domain_type}'><name>adopted-live</name><uuid>{guest_uuid}</uuid>"
            "<memory unit='MiB'>128</memory><vcpu>1</vcpu>"
            "<os><type arch='x86_64'>hvm</type></os>"
            "<devices>"
            f"<disk type='file' device='disk'><driver name='qemu' type='qcow2'/>"
            f"<source file='{vol_path}'/><target dev='vda' bus='virtio'/></disk>"
            "<interface type='user'><model type='virtio'/></interface>"
            "<graphics type='vnc' port='-1' autoport='yes' listen='127.0.0.1'/>"
            "</devices></domain>"
        )
        await real_host.client.start_domain(domain)
        await chain.poll()

        vms_resp = (await chain.backend.browser.get(f"/api/v1/vms?node_id={chain.node_id}")).json()
        discovered = [item for item in vms_resp["items"] if item["domain_uuid"] == str(guest_uuid)]
        assert len(discovered) == 1
        assert discovered[0]["state"] == "running"

        adopted = await chain.backend.post(
            f"{PROJECT_BASE}/vms",
            {"node_id": str(chain.node_id), "libvirt_uuid": str(guest_uuid)},
            headers=key(),
        )
        assert adopted.status_code == 202, adopted.text
        vm_id = UUID(adopted.json()["vm_id"])
        await chain.settle()
        await chain.poll()

        grant = await chain.backend.post(f"{PROJECT_BASE}/vms/{vm_id}/console", {"protocol": "vnc"})
        assert grant.status_code == 200, grant.text
        stream_path = grant.json()["stream_path"]
        ws_url = chain.backend_url.replace("http://", "ws://") + stream_path
        cookies = browser_cookies(chain.backend, dict(grant.headers))

        async with connect(
            ws_url,
            origin=Origin(ORIGIN),
            additional_headers={"Cookie": cookies},
            proxy=None,
        ) as stream:
            greeting = await asyncio.wait_for(stream.recv(), 10.0)
            assert isinstance(greeting, bytes)
            assert greeting.startswith(b"RFB ")

            vm_running = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
            started = await chain.backend.post(
                f"{PROJECT_BASE}/vms/{vm_id}/actions",
                {"operation": "start", "expected_generation": vm_running["generation"]},
                headers=key(),
            )
            assert started.status_code == 202, started.text
            await chain.settle()
            await chain.poll()
            await asyncio.sleep(0.35)

            await stream.send(b"RFB 003.008\n")
            security_types = await asyncio.wait_for(stream.recv(), 3)
            assert isinstance(security_types, bytes) and security_types

        await real_host.client.destroy_domain(domain)
        await chain.poll()
        vm_stopped = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        assert vm_stopped["observed_state"] == "stopped"

        started = await chain.backend.post(
            f"{PROJECT_BASE}/vms/{vm_id}/actions",
            {"operation": "start", "expected_generation": vm_stopped["generation"]},
            headers=key(),
        )
        assert started.status_code == 202, started.text
        await chain.settle()
        await chain.poll()

        assert await real_host.client.is_domain_active(domain)
        vm_restarted = (await chain.backend.browser.get(f"{PROJECT_BASE}/vms/{vm_id}")).json()
        assert vm_restarted["observed_state"] == "running"


@pytest.mark.parametrize(("staged", "device_boot"), [(False, None), (True, None), (True, "cdrom"), (True, "disk")])
async def test_real_browser_iso_read_only_relay_and_eject(
    database_url: str, pki: Path, tmp_path: Path, real_host: RealHost, staged: bool, device_boot: str | None
) -> None:
    """
    Mount a browser file through the real mTLS backend and libvirt, read it using QEMU, and eject on disconnect.

    :param database_url: Per-test database.
    :param pki: Test PKI.
    :param tmp_path: Test directory.
    :param real_host: Isolated libvirt session.
    :param staged: Attach while stopped before issuing start.
    :param device_boot: Existing first boot device for per-device boot priorities.
    """
    qemu_io = shutil.which("qemu-io")
    if qemu_io is None:
        pytest.skip("qemu-io is required")

    async with real_chain(database_url, pki, tmp_path, real_host, browser_iso=True) as chain:
        queued = await chain.backend.post(
            f"{PROJECT_BASE}/provision",
            {
                "name": "browser-iso-vm",
                "vcpus": 1,
                "memory_mib": 256,
                "disk_gib": 1,
                "storage_pool_id": str(chain.pool_id),
                "network_id": str(chain.network_id),
            },
            headers=key(),
        )
        assert queued.status_code == 202, queued.text
        vm_id = UUID(queued.json()["vm_id"])
        await chain.settle()
        await chain.poll()
        url = f"{PROJECT_BASE}/vms/{vm_id}"
        vm = (await chain.backend.browser.get(url)).json()
        # The isolated session cannot create a bridged tap device. The optical test needs no NIC.
        domain = await real_host.client.lookup_domain(UUID(vm["libvirt_uuid"]))
        assert domain.devices is not None
        assert domain.os is not None
        devices = domain.devices.model_copy(update={"interfaces": []})
        if device_boot is not None:
            disks = [
                disk.model_copy(update={"boot": DeviceBoot(order=1 if disk.device == device_boot else 2)})
                for disk in devices.disks
            ]
            devices = devices.model_copy(update={"disks": disks})
            domain = domain.model_copy(update={"os": domain.os.model_copy(update={"boots": []})})

        await real_host.client.define_domain(domain.model_copy(update={"devices": devices}))
        assert domain.os is not None
        original_boot_order = domain.os.boots
        original_device_boot = [disk.boot for disk in devices.disks]

        if not staged:
            start = await chain.backend.post(
                f"{url}/actions", {"operation": "start", "expected_generation": vm["generation"]}, headers=key()
            )
            assert start.status_code == 202, start.text
            await chain.settle()
            await chain.poll()
            vm = (await chain.backend.browser.get(url)).json()
            task = (await chain.backend.browser.get(f"{PROJECT_BASE}/tasks/{start.json()['task_id']}")).json()
            if vm["observed_state"] != "running":
                pytest.fail(str(task))
        guest = UUID(vm["libvirt_uuid"])
        iso = bytes([0x42]) * (4 << 20)
        session = (await chain.backend.browser.get("/auth/session")).json()
        ws_url = (
            chain.backend_url.replace("http://", "ws://")
            + f"{url}/browser-iso?size_bytes={len(iso)}&generation={vm['generation']}"
        )
        cookies = browser_cookies(chain.backend, {})
        # Refuse a cross-origin socket and a missing/forged CSRF proof before mounting anything.
        with pytest.raises(InvalidStatus):
            async with connect(
                ws_url, origin=Origin("https://untrusted.invalid"), additional_headers={"Cookie": cookies}, proxy=None
            ):
                pytest.fail("cross-origin browser received access")
        async with connect(
            ws_url, origin=Origin(ORIGIN), additional_headers={"Cookie": cookies}, proxy=None
        ) as rejected:
            await rejected.send("forged-csrf-proof")
            with pytest.raises(ConnectionClosedError):
                await rejected.recv()
        original = await real_host.client.lookup_domain(guest)
        assert original.devices is not None
        assert not any(
            isinstance(d, NetworkDisk) and d.target and d.target.dev == ISO_TARGET for d in original.devices.disks
        )

        received: list[MediaRange] = []
        mounted = asyncio.Event()
        async with connect(ws_url, origin=Origin(ORIGIN), additional_headers={"Cookie": cookies}, proxy=None) as stream:
            await stream.send(session["csrf_token"])

            if staged:
                status = MediaStatus.model_validate_json(await asyncio.wait_for(stream.recv(), 10))
                assert status.state == "staged", status.detail
                assert status.session_id is not None
                assert not await real_host.client.is_domain_active(guest)
                start = await chain.backend.post(
                    f"{url}/actions",
                    {
                        "operation": "start",
                        "expected_generation": vm["generation"],
                        "browser_media_session_id": str(status.session_id),
                    },
                    headers=key(),
                )
                assert start.status_code == 202, start.text

            async def answer_ranges() -> None:
                """
                Answer browser range requests using a local deterministic ISO fixture.
                """
                async for frame in stream:
                    if isinstance(frame, bytes):
                        span = MediaRange.from_frame(frame, len(iso))
                        received.append(span)
                        await stream.send(iso[span.offset : span.offset + span.length])
                    else:
                        status = MediaStatus.model_validate_json(frame)
                        assert status.state == "mounted", status.detail
                        mounted.set()

            reader = asyncio.create_task(answer_ranges())
            try:
                if staged:
                    await chain.settle()
                    await chain.poll()
                    result = (await chain.backend.browser.get(start.json()["task_url"])).json()
                    assert result["status"] == "SUCCEEDED", result
                    assert result["stage"] == "browser-iso-booted"

                async with asyncio.timeout(15):
                    while not mounted.is_set():
                        if reader.done():
                            reader.result()
                            pytest.fail("browser ISO disconnected before mount")
                        await asyncio.sleep(0.05)

                domain = await real_host.client.lookup_domain(guest)
                assert domain.devices is not None
                disk = next(d for d in domain.devices.disks if d.target and d.target.dev == ISO_TARGET)
                if staged:
                    assert domain.os is not None
                    if device_boot is None:
                        assert domain.os.boots[0].dev == "cdrom"
                    else:
                        assert not domain.os.boots
                        assert disk.boot is not None and disk.boot.order == 1

                    assert await real_host.client.is_domain_persistent(guest)

                assert isinstance(disk, NetworkDisk) and disk.readonly is not None and disk.source is not None
                host = disk.source.hosts[0]
                nbd_url = f"nbd://{host.name}:{host.port}/{disk.source.name}"
                process = await asyncio.create_subprocess_exec(
                    qemu_io,
                    "-r",
                    "-f",
                    "raw",
                    "-c",
                    "read -P 0x42 0 1M",
                    nbd_url,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                output, _ = await asyncio.wait_for(process.communicate(), 10)
                assert process.returncode == 0, output.decode()
                assert received and all(span.length <= 256 * 1024 for span in received)
            finally:
                await stream.close()
                await asyncio.gather(reader, return_exceptions=True)

        for _ in range(100):
            domain = await real_host.client.lookup_domain(guest)
            assert domain.devices is not None
            live_disk = next((d for d in domain.devices.disks if d.target and d.target.dev == ISO_TARGET), None)
            if live_disk is None or (
                isinstance(live_disk, FileDisk) and (live_disk.source is None or not live_disk.source.file)
            ):
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail(
                f"media remained attached: {type(live_disk).__name__}; "
                f"source type {type(getattr(live_disk, 'source', None)).__name__}"
            )

        assert await real_host.client.is_domain_active(guest)
        await chain.poll()
        vm = (await chain.backend.browser.get(url)).json()
        rebooted = await chain.backend.post(
            f"{url}/force-reboot",
            {"reason": "verify power cycle", "expected_generation": vm["generation"]},
            headers=key(),
        )
        assert rebooted.status_code == 202, rebooted.text
        await chain.settle()
        result = (await chain.backend.browser.get(rebooted.json()["task_url"])).json()
        assert result["status"] == "SUCCEEDED", result
        assert result["stage"] == "force-rebooted"
        assert await real_host.client.is_domain_active(guest)
        restored = await real_host.client.lookup_domain(guest)
        assert restored.os is not None
        assert restored.os.boots == original_boot_order
        assert restored.devices is not None
        assert [disk.boot for disk in restored.devices.disks] == original_device_boot
        disk = next(d for d in restored.devices.disks if d.target and d.target.dev == ISO_TARGET)
        assert isinstance(disk, FileDisk) and (disk.source is None or not disk.source.file)
