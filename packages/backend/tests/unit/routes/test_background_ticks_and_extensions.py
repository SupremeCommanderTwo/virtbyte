"""
Backend module tests for collector ticks, QGA, PCI passthrough, NIC filters, encrypted S3 backups, SSH vault & snippets.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

import httpx
import pytest
from compute_support import DEFINITION, HOST, PROJECT, World, adopt_body, build_world, key
from fastapi import Depends
from harness import ORIGIN, LocalBackend
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.dependencies import get_clock, get_db_session, get_extensions_service
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import PowerAction
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.integrations.s3_backup import decrypt_backup_payload
from virtbyte_backend.models import (
    AlarmEvent,
    ManagedVm,
    MetricSample,
    Network,
    NetworkPort,
    Node,
    ScheduledTask,
    SecurityGroup,
    UsageSample,
    VmBackup,
)
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.enterprise import TenancyService
from virtbyte_backend.services.extensions import ExtensionsService
from virtbyte_backend.services.extensions.service import VaultOptions
from virtbyte_backend.services.operations_ha import AutomationService, MonitoringService
from virtbyte_backend.services.operations_ha.scheduler import ScheduleDispatchers
from virtbyte_backend.services.resilience import ResilienceService
from virtbyte_contracts.agent import (
    CAPABILITY_GUEST_AGENT,
    CAPABILITY_HOST_DEVICES,
    CAPABILITY_NETWORK_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.commands import CommandKind
from virtbyte_contracts.guest_device import (
    GuestFilesystemSpec,
    GuestFreezeResult,
    GuestFstrimResult,
    GuestFstrimSpec,
    GuestInspectResult,
    GuestInterfaceAddressSpec,
    GuestInterfaceSpec,
    GuestOsInfo,
    GuestPasswordSpec,
    GuestSshKeysSpec,
    GuestTimeSyncResult,
    GuestVcpuInfo,
    GuestVcpuResult,
    GuestVcpuToggleSpec,
    HostDeviceActionResult,
    HostDeviceActionSpec,
    HostDeviceAttachSpec,
    HostDeviceInfo,
    NicSecurityBindSpec,
)
from virtbyte_contracts.observation import NodeObservation

BASE = f"/api/v1/projects/{PROJECT}"
POOL_UUID = UUID("77777777-7777-7777-7777-777777777777")
NET_UUID = UUID("88888888-8888-8888-8888-888888888888")


class _ExtensionStubAgents:
    def __init__(self) -> None:
        self.attached_hostdevs: list[tuple[UUID, HostDeviceAttachSpec]] = []
        self.detached_hostdevs: list[tuple[UUID, HostDeviceAttachSpec]] = []
        self.nic_bindings: list[tuple[UUID, NicSecurityBindSpec]] = []
        self.ssh_injections: list[tuple[UUID, GuestSshKeysSpec]] = []
        self.passwords: list[tuple[UUID, GuestPasswordSpec]] = []
        self.fstrim_calls: list[tuple[UUID, GuestFstrimSpec]] = []
        self.time_sync_calls: list[UUID] = []
        self.vcpu_calls: list[tuple[UUID, GuestVcpuToggleSpec]] = []

    async def inspect_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestInspectResult:
        _ = (endpoint, pin)
        return GuestInspectResult(
            vm_uuid=vm_uuid,
            interfaces=[
                GuestInterfaceSpec(
                    name="eth0",
                    hwaddr="52:54:00:cc:dd:01",
                    addresses=[GuestInterfaceAddressSpec(ip_type="ipv4", addr="10.99.0.10", prefix=24)],
                )
            ],
            filesystems=[GuestFilesystemSpec(mountpoint="/", name="vda1", fs_type="ext4")],
            hostname="ext-vm.local",
            timezone="UTC",
            os_info=GuestOsInfo(name="Ubuntu", pretty_name="Ubuntu 24.04 LTS", version="24.04", kernel_release="6.8.0"),
            vcpus=GuestVcpuInfo(online="0-1", offlinable="1"),
        )

    async def freeze_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        _ = (endpoint, pin)
        return GuestFreezeResult(vm_uuid=vm_uuid, action="freeze", filesystem_count=2)

    async def thaw_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        _ = (endpoint, pin)
        return GuestFreezeResult(vm_uuid=vm_uuid, action="thaw", filesystem_count=2)

    async def trim_guest_filesystems(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestFstrimSpec
    ) -> GuestFstrimResult:
        _ = (endpoint, pin)
        self.fstrim_calls.append((vm_uuid, spec))
        return GuestFstrimResult(vm_uuid=vm_uuid, mountpoint=spec.mountpoint, completed=True)

    async def sync_guest_time(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestTimeSyncResult:
        _ = (endpoint, pin)
        self.time_sync_calls.append(vm_uuid)
        return GuestTimeSyncResult(vm_uuid=vm_uuid, synced_unix_ms=1_700_000_000_000)

    async def set_guest_vcpus(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestVcpuToggleSpec
    ) -> GuestVcpuResult:
        _ = (endpoint, pin)
        self.vcpu_calls.append((vm_uuid, spec))
        return GuestVcpuResult(
            vm_uuid=vm_uuid,
            vcpus=GuestVcpuInfo(online="0-1" if spec.online else "0", offlinable="1"),
        )

    async def set_guest_ssh_keys(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestSshKeysSpec) -> None:
        _ = (endpoint, pin)
        self.ssh_injections.append((vm_uuid, spec))

    async def set_guest_password(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestPasswordSpec) -> None:
        _ = (endpoint, pin)
        self.passwords.append((vm_uuid, spec))

    async def list_host_devices(
        self, endpoint: str, *, pin: bytes, capability: str | None = None
    ) -> list[HostDeviceInfo]:
        _ = (endpoint, pin, capability)
        return [
            HostDeviceInfo(
                name="pci_0000_03_00_0",
                capability="pci",
                driver="vfio-pci",
                vendor_id="0x10de",
                vendor_name="NVIDIA",
                product_id="0x2684",
                product_name="RTX 4090",
                pci_domain="0x0000",
                pci_bus="0x03",
                pci_slot="0x00",
                pci_function="0x0",
                iommu_group=7,
            )
        ]

    async def manage_host_device(
        self, endpoint: str, *, pin: bytes, device_name: str, spec: HostDeviceActionSpec
    ) -> HostDeviceActionResult:
        _ = (endpoint, pin)
        return HostDeviceActionResult(device_name=device_name, action=spec.action, completed=True)

    async def attach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        _ = (endpoint, pin)
        self.attached_hostdevs.append((vm_uuid, spec))

    async def detach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        _ = (endpoint, pin)
        self.detached_hostdevs.append((vm_uuid, spec))

    async def bind_nic_security_group(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: NicSecurityBindSpec
    ) -> None:
        _ = (endpoint, pin)
        self.nic_bindings.append((vm_uuid, spec))


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


async def test_background_automation_ticks(world: World) -> None:
    headers = await _csrf(world.local)

    # Create node alarm rule and trigger live telemetry evaluation tick
    assert (
        await world.local.browser.post(
            "/api/v1/monitoring/alarms",
            json={
                "project_id": str(PROJECT),
                "name": "node-cpu-hot",
                "target_kind": "node",
                "target_id": str(world.node_id),
                "metric": "cpu_percent",
                "operator": "gte",
                "threshold": 80.0,
            },
            headers=headers,
        )
    ).status_code == 201

    dom = await world.libvirt.define_domain(DEFINITION.format(name="cron-vm"))
    guest_uuid = UUID(str(dom.uuid))
    observation = NodeObservation.model_validate(
        {
            "host": {
                **HOST,
                "cpu_usage_percent": 91.0,
                "memory_total_bytes": 16 * (1 << 30),
                "memory_available_bytes": 4 * (1 << 30),
            },
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 8002000,
                "hypervisor_version": 8002000,
                "vms": [
                    {
                        "uuid": str(guest_uuid),
                        "name": "cron-vm",
                        "state": "stopped",
                        "vcpus": 2,
                        "memory_bytes": 1 << 30,
                    }
                ],
            },
            "capabilities": [CAPABILITY_VM_ACTIONS],
            "collected_at_unix_ms": 1_700_000_000_000,
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, observation)

    resp = await world.local.post(f"{BASE}/vms", adopt_body(world, guest_uuid), key())
    assert resp.status_code == 202
    vm_id = UUID(resp.json()["vm_id"])

    # Create a scheduled task whose next_run_at is already due
    dispatched: list[tuple[UUID, UUID, CommandKind]] = []

    class _StubPower:
        async def request_action(
            self,
            vm_ref: VmRef,
            action: PowerAction,
            *,
            context: OperationContext,
        ) -> TaskAccepted:
            _ = context
            dispatched.append((vm_ref.project_id, vm_ref.vm_id, action.kind))
            return TaskAccepted(
                task_id=uuid4(),
                vm_id=vm_ref.vm_id,
                task_url=f"/api/v1/projects/{vm_ref.project_id}/tasks/{uuid4()}",
                replayed=False,
            )

    async with world.local.services.database.transaction() as session:
        node = await session.get(Node, world.node_id)
        assert node is not None
        mon = MonitoringService(session, world.local.clock)
        await mon.record_node_telemetry(node)

        due_task = ScheduledTask(
            project_id=PROJECT,
            vm_id=vm_id,
            name="nightly-start",
            action="start",
            cron_expr="0 * * * *",
            next_run_at=world.local.clock() - timedelta(minutes=5),
        )
        session.add(due_task)
        await session.flush()

        auto = AutomationService(session, world.local.clock)
        executed = await auto.run_due_schedules(ScheduleDispatchers(power=_StubPower()))
        assert executed == 1

        freshness = FreshnessPolicy(suspect_after=timedelta(seconds=60), offline_after=timedelta(seconds=300))
        admission = Admission(session, freshness, world.local.clock)
        metered = await TenancyService(session, admission, world.local.clock).meter_all_projects()
        assert metered >= 1

        await ResilienceService(session, admission, None, world.local.clock).run_background_ticks(freshness)

    assert dispatched == [(PROJECT, vm_id, CommandKind.START)]

    async with world.local.services.database.session() as session:
        samples = list((await session.scalars(select(MetricSample))).all())
        events = list((await session.scalars(select(AlarmEvent))).all())
        usage = list((await session.scalars(select(UsageSample))).all())
        sched = await session.scalar(select(ScheduledTask).where(ScheduledTask.name == "nightly-start"))
        assert len(samples) >= 1
        assert any(e.observed_value == 91.0 for e in events)
        assert len(usage) >= 1
        assert sched is not None and sched.last_status == "DISPATCHED"


async def test_qga_hostdev_nic_security_s3_backups_and_libraries(world: World) -> None:
    headers = await _csrf(world.local)
    stub_agents = _ExtensionStubAgents()
    s3_uploads: list[tuple[str, dict[str, str], bytes]] = []

    def handle_s3(request: httpx.Request) -> httpx.Response:
        s3_uploads.append((str(request.url), dict(request.headers), bytes(request.content)))
        return httpx.Response(200, headers={"etag": '"mock-etag-123"'})

    s3_transport = httpx.MockTransport(handle_s3)

    def _override_extensions() -> Any:
        def provide(
            session: Annotated[AsyncSession, Depends(get_db_session)],
            clock: Annotated[Any, Depends(get_clock)],
        ) -> ExtensionsService:
            return ExtensionsService(session, stub_agents, clock, vault_options=VaultOptions(s3_transport=s3_transport))

        return provide

    world.local.app.dependency_overrides[get_extensions_service] = _override_extensions()

    dom = await world.libvirt.define_domain(DEFINITION.format(name="ext-vm"))
    guest_uuid = UUID(str(dom.uuid))
    observation = NodeObservation.model_validate(
        {
            "host": HOST,
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 8002000,
                "hypervisor_version": 8002000,
                "vms": [
                    {"uuid": str(guest_uuid), "name": "ext-vm", "state": "running", "vcpus": 2, "memory_bytes": 1 << 30}
                ],
            },
            "capabilities": [
                CAPABILITY_VM_ACTIONS,
                CAPABILITY_GUEST_AGENT,
                CAPABILITY_HOST_DEVICES,
                CAPABILITY_NETWORK_ADMIN,
            ],
            "collected_at_unix_ms": 1_700_000_000_000,
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, observation)

    adopt = await world.local.post(f"{BASE}/vms", adopt_body(world, guest_uuid), key())
    assert adopt.status_code == 202
    vm_id = UUID(adopt.json()["vm_id"])

    # Seed second VM, Network, NetworkPort, SecurityGroup, and READY VmBackup for integrated verification
    second_vm_id = uuid4()
    backup_id = uuid4()
    async with world.local.services.database.transaction() as session:
        session.add(
            ManagedVm(
                id=second_vm_id,
                project_id=PROJECT,
                node_id=world.node_id,
                libvirt_uuid=uuid4(),
                name="other-vm",
                vcpus=1,
                memory_bytes=512 * (1 << 20),
            )
        )
        net = Network(
            id=NET_UUID,
            node_id=world.node_id,
            network_uuid=NET_UUID,
            name="prod-net",
            active=True,
            first_seen_at=world.local.clock(),
        )
        session.add(net)
        await session.flush()
        session.add(NetworkPort(project_id=PROJECT, vm_id=vm_id, network_id=NET_UUID, slot=0, mac="52:54:00:cc:dd:01"))
        session.add(
            SecurityGroup(
                project_id=PROJECT, name="db-strict", rules=[{"direction": "in", "protocol": "tcp", "port": 5432}]
            )
        )
        session.add(
            VmBackup(
                id=backup_id,
                project_id=PROJECT,
                vm_id=vm_id,
                node_id=world.node_id,
                name="daily-snap",
                state="READY",
                size_bytes=4096,
                checksums={"root": "deadbeef"},
                disks=[{"role": "root", "volume_name": "vda.qcow2"}],
                config={"vcpus": 2, "memory_mib": 1024},
            )
        )

    # 1. SSH Key Vault & Cloud-Init Snippet Library
    ssh_res = await world.local.browser.post(
        f"{BASE}/ssh-keys",
        json={"name": "ops-ed25519", "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyData ops@example"},
        headers=headers,
    )
    assert ssh_res.status_code == 201
    ssh_key_id = ssh_res.json()["id"]
    assert ssh_res.json()["fingerprint"].startswith("SHA256:")

    snip_res = await world.local.browser.post(
        f"{BASE}/cloud-init-snippets",
        json={
            "name": "docker-host",
            "description": "Install Docker Engine",
            "user_data": "#cloud-config\npackage_update: true\n",
            "packages": ["docker.io", "qemu-guest-agent"],
            "default_username": "ubuntu",
        },
        headers=headers,
    )
    assert snip_res.status_code == 201
    snippet_id = snip_res.json()["id"]
    assert len((await world.local.browser.get(f"{BASE}/cloud-init-snippets")).json()) == 1

    # 2. QEMU Guest Agent endpoints (using vault SSH key ID)
    qga_info = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/guest-agent")).json()
    assert qga_info["interfaces"][0]["addresses"][0]["addr"] == "10.99.0.10"
    assert qga_info["hostname"] == "ext-vm.local"
    assert qga_info["os_info"]["pretty_name"] == "Ubuntu 24.04 LTS"
    assert (await world.local.browser.post(f"{BASE}/vms/{vm_id}/guest-agent/freeze", headers=headers)).json()[
        "filesystem_count"
    ] == 2
    assert (await world.local.browser.post(f"{BASE}/vms/{vm_id}/guest-agent/thaw", headers=headers)).status_code == 200
    fstrim_res = await world.local.browser.post(
        f"{BASE}/vms/{vm_id}/guest-agent/fstrim",
        json={"mountpoint": "/", "minimum_bytes": 1024},
        headers=headers,
    )
    assert fstrim_res.status_code == 200 and fstrim_res.json()["completed"] is True
    assert (await world.local.browser.post(f"{BASE}/vms/{vm_id}/guest-agent/time-sync", headers=headers)).json()[
        "synced_unix_ms"
    ] == 1_700_000_000_000
    vcpu_res = await world.local.browser.put(
        f"{BASE}/vms/{vm_id}/guest-agent/vcpus",
        json={"cpus": "1", "online": False},
        headers=headers,
    )
    assert vcpu_res.status_code == 200 and vcpu_res.json()["vcpus"]["online"] == "0"
    assert (
        await world.local.browser.put(
            f"{BASE}/vms/{vm_id}/guest-agent/ssh-keys",
            json={"username": "ubuntu", "vault_key_ids": [ssh_key_id], "append": False},
            headers=headers,
        )
    ).status_code == 204
    assert len(stub_agents.ssh_injections) == 1
    assert stub_agents.ssh_injections[0][1].keys == ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyData ops@example"]
    assert (
        await world.local.browser.put(
            f"{BASE}/vms/{vm_id}/guest-agent/password",
            json={"username": "ubuntu", "password": "new-password"},
            headers=headers,
        )
    ).status_code == 204

    # 3. Host PCI/USB passthrough discovery, reservation conflict, detach
    synced = (
        await world.local.browser.post(f"/api/v1/nodes/{world.node_id}/host-devices/sync", headers=headers)
    ).json()
    assert len(synced) == 1
    dev_id = synced[0]["id"]

    attached = (
        await world.local.browser.post(
            f"{BASE}/vms/{vm_id}/host-devices/attach",
            json={"device_id": dev_id, "driver_name": "vfio", "detach_host_driver": True},
            headers=headers,
        )
    ).json()
    assert attached["vm_id"] == str(vm_id)
    assert attached["detached_from_host"] is True

    # Reservation conflict for another VM
    conflict = await world.local.browser.post(
        f"{BASE}/vms/{second_vm_id}/host-devices/attach",
        json={"device_id": dev_id},
        headers=headers,
    )
    assert conflict.status_code == 409

    detached = (
        await world.local.browser.post(
            f"{BASE}/vms/{vm_id}/host-devices/detach",
            json={"device_id": dev_id, "reattach_host_driver": True},
            headers=headers,
        )
    ).json()
    assert detached["vm_id"] is None
    assert detached["detached_from_host"] is False

    # 4. Dynamic per-NIC security group binding & clearing
    nics = (await world.local.browser.get(f"{BASE}/vms/{vm_id}/nics")).json()
    assert len(nics) == 1 and nics[0]["security_group_name"] is None

    bound = (
        await world.local.browser.put(
            f"{BASE}/vms/{vm_id}/nics/52:54:00:cc:dd:01/security-group",
            json={"security_group_name": "db-strict", "live": True},
            headers=headers,
        )
    ).json()
    assert bound["security_group_name"] == "db-strict"
    assert stub_agents.nic_bindings[-1][1].filter_name == "db-strict"

    cleared = (
        await world.local.browser.put(
            f"{BASE}/vms/{vm_id}/nics/52:54:00:cc:dd:01/security-group",
            json={"security_group_name": None, "live": True},
            headers=headers,
        )
    ).json()
    assert cleared["security_group_name"] is None

    # 5. Offsite S3 Backup Target & AES-256-GCM SigV4 replication
    target_res = await world.local.browser.post(
        f"{BASE}/backup-targets",
        json={
            "name": "offsite-minio",
            "kind": "s3-compatible",
            "endpoint_url": "https://s3.example.org",
            "bucket": "virtbyte-backups",
            "region": "us-east-1",
            "prefix": "prod/",
            "access_key_id": "AKIAEXAMPLE123",
            "secret_access_key": "super-secret-s3-key",
            "encryption_enabled": True,
        },
        headers=headers,
    )
    assert target_res.status_code == 201
    target_id = target_res.json()["id"]
    assert "secret_key_enc" not in target_res.json()

    repl_res = await world.local.browser.post(
        f"{BASE}/vms/{vm_id}/backups/{backup_id}/replicate",
        json={"target_id": target_id, "encryption_passphrase": "backup-passphrase-2026"},
        headers=headers,
    )
    assert repl_res.status_code == 200
    repl_json = repl_res.json()
    assert repl_json["encrypted"] is True
    assert repl_json["etag"] == '"mock-etag-123"'
    assert len(s3_uploads) == 1
    upload_url, upload_headers, cipher_blob = s3_uploads[0]
    assert upload_url == f"https://s3.example.org/virtbyte-backups/prod/{vm_id}/{backup_id}.json.enc"
    assert upload_headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE123/")
    assert b"daily-snap" not in cipher_blob  # Must be encrypted ciphertext, not plaintext!
    plaintext = decrypt_backup_payload(cipher_blob, "backup-passphrase-2026")
    assert b"daily-snap" in plaintext

    # Cleanup resources
    assert (await world.local.browser.delete(f"{BASE}/backup-targets/{target_id}", headers=headers)).status_code == 204
    assert (await world.local.browser.delete(f"{BASE}/ssh-keys/{ssh_key_id}", headers=headers)).status_code == 204
    assert (
        await world.local.browser.delete(f"{BASE}/cloud-init-snippets/{snippet_id}", headers=headers)
    ).status_code == 204

    world.local.app.dependency_overrides.clear()


async def test_backup_target_encryption_uses_configured_key_and_supports_legacy_fallback(world: World) -> None:
    from virtbyte_backend.integrations.s3_backup import encrypt_backup_payload
    from virtbyte_backend.services.extensions import _LEGACY_TARGET_KEY_PEPPER

    custom = ExtensionsService(
        world.local.services.database.session(),
        None,
        world.local.clock,
        vault_options=VaultOptions(encryption_key="k1"),
    )
    assert custom._envelope_key == "k1"

    legacy_blob, _ = encrypt_backup_payload(b"legacy-secret", _LEGACY_TARGET_KEY_PEPPER)
    assert custom._decrypt_target_secret(legacy_blob) == b"legacy-secret"
