"""
Agent module tests for QEMU Guest Agent, PCI/USB host passthrough, dynamic NIC nwfilter binding, and quiesced snapshots.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.rpc.protocol.types import DomainFsinfo, DomainGetTimeRet, DomainInterface, DomainIpAddr
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.nodedev.nodedev import Device
from libvirtpy.xml.storage import Volume

from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.services.guest_device import GuestDeviceService
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_contracts.agent import (
    CAPABILITY_GUEST_AGENT,
    CAPABILITY_HOST_DEVICES,
    GUEST_AGENT_PATH,
    HOST_DEVICES_PATH,
)
from virtbyte_contracts.commands import (
    CommandKind,
    CommandOutcome,
    CommandRequest,
    HardwareProfile,
    SnapshotSpec,
)

_PCI_NODEDEV_XML = """
<device>
  <name>pci_0000_01_00_0</name>
  <parent>pci_0000_00_01_0</parent>
  <driver><name>nvidia</name></driver>
  <capability type='pci'>
    <domain>0</domain>
    <bus>1</bus>
    <slot>0</slot>
    <function>0</function>
    <product id='0x2684'>AD102 GeForce RTX 4090</product>
    <vendor id='0x10de'>NVIDIA Corporation</vendor>
    <iommuGroup number='12'/>
  </capability>
</device>
""".strip()

_USB_NODEDEV_XML = """
<device>
  <name>usb_1_3</name>
  <parent>usb_usb1</parent>
  <capability type='usb_device'>
    <bus>1</bus>
    <device>4</device>
    <product id='0x5555'>Hardware Security Key</product>
    <vendor id='0x1050'>Yubico</vendor>
  </capability>
</device>
""".strip()


class _GuestDeviceLibvirtClient(AsyncLibvirtClient):
    """
    FakeLibvirt-backed client that also records QGA and nodedev driver syscalls.
    """

    def __init__(self, fake: FakeLibvirt) -> None:
        super().__init__(AsyncFakeTransport(fake))
        self.frozen: list[str] = []
        self.thawed: list[str] = []
        self.ssh_key_calls: list[tuple[str, list[str], int]] = []
        self.password_calls: list[tuple[str, str]] = []
        self.driver_actions: list[tuple[str, str]] = []
        self.fstrim_calls: list[tuple[str | None, int]] = []
        self.time_sync_calls: list[tuple[int, int, int]] = []
        self.guest_vcpu_online = "0-1"
        self.vcpu_calls: list[tuple[str, bool]] = []

    async def list_domain_interface_addresses(
        self, domain: int | str | UUID | Domain, source: int = 0, *, flags: int = 0
    ) -> list[DomainInterface]:
        _ = (domain, source, flags)
        return [
            DomainInterface(
                name="ens3",
                hwaddr="52:54:00:aa:bb:22",
                addrs=[DomainIpAddr(type=0, addr="10.20.0.15", prefix=24)],
            )
        ]

    async def get_domain_fsinfo(self, domain: int | str | UUID | Domain, *, flags: int = 0) -> list[DomainFsinfo]:
        _ = (domain, flags)
        return [DomainFsinfo(mountpoint="/", name="vda1", fstype="ext4", dev_aliases=["vda"])]

    async def freeze_domain_filesystems(
        self, domain: int | str | UUID | Domain, mount_points: list[str] | None = None, *, flags: int = 0
    ) -> int:
        _ = (mount_points, flags)
        self.frozen.append(str(getattr(domain, "name", domain)))
        return 1

    async def thaw_domain_filesystems(
        self, domain: int | str | UUID | Domain, mount_points: list[str] | None = None, *, flags: int = 0
    ) -> int:
        _ = (mount_points, flags)
        self.thawed.append(str(getattr(domain, "name", domain)))
        return 1

    async def set_domain_authorized_ssh_keys(
        self, domain: int | str | UUID | Domain, user: str, keys: list[str], *, flags: int = 0
    ) -> None:
        _ = domain
        self.ssh_key_calls.append((user, list(keys), flags))

    async def set_domain_user_password(
        self, domain: int | str | UUID | Domain, user: str, password: str, *, flags: int = 0
    ) -> None:
        _ = (domain, flags)
        self.password_calls.append((user, password))

    async def detach_node_device(self, device: str | Device, driver: str | None = None, *, flags: int = 0) -> None:
        _ = (driver, flags)
        self.driver_actions.append(("detach", str(device)))

    async def reattach_node_device(self, device: str | Device, *, flags: int = 0) -> None:
        _ = flags
        self.driver_actions.append(("reattach", str(device)))

    async def reset_node_device(self, device: str | Device, *, flags: int = 0) -> None:
        _ = flags
        self.driver_actions.append(("reset", str(device)))

    async def get_domain_guest_info(
        self, domain: int | str | UUID | Domain, info_types: int = 0, *, flags: int = 0
    ) -> dict[str, int | float | bool | str]:
        _ = (domain, info_types, flags)
        return {
            "hostname": "qga-vm.local",
            "timezone.name": "UTC",
            "os.name": "Ubuntu",
            "os.pretty-name": "Ubuntu 24.04 LTS",
            "os.version": "24.04",
            "os.kernel-release": "6.8.0-generic",
            "os.machine": "x86_64",
            "user.count": 1,
            "user.0.name": "ubuntu",
            "user.0.login-time": 1_700_000_000_000,
        }

    async def get_domain_time(self, domain: int | str | UUID | Domain, *, flags: int = 0) -> DomainGetTimeRet:
        _ = (domain, flags)
        return DomainGetTimeRet(seconds=1_700_000_000, nseconds=0)

    async def set_domain_time(
        self,
        domain: int | str | UUID | Domain,
        seconds: int,
        nanoseconds: int = 0,
        *,
        flags: int = 0,
    ) -> None:
        _ = domain
        self.time_sync_calls.append((seconds, nanoseconds, flags))

    async def trim_domain_filesystems(
        self,
        domain: int | str | UUID | Domain,
        mount_point: str | None = None,
        minimum: int = 0,
        *,
        flags: int = 0,
    ) -> None:
        _ = (domain, flags)
        self.fstrim_calls.append((mount_point, minimum))

    async def get_domain_guest_vcpus(
        self, domain: int | str | UUID | Domain, *, flags: int = 0
    ) -> dict[str, int | float | bool | str]:
        _ = (domain, flags)
        return {"online": self.guest_vcpu_online, "offlinable": "1"}

    async def set_domain_guest_vcpus(
        self, domain: int | str | UUID | Domain, cpus: str, online: bool, *, flags: int = 0
    ) -> None:
        _ = (domain, flags)
        self.vcpu_calls.append((cpus, online))
        self.guest_vcpu_online = "0-1" if online else "0"


async def test_qga_hostdev_nic_filter_and_quiesced_snapshot() -> None:
    fake = FakeLibvirt()
    client = _GuestDeviceLibvirtClient(fake)
    pool_uuid = UUID("11111111-1111-1111-1111-111111111111")
    net_uuid = UUID("22222222-2222-2222-2222-222222222222")

    pool = await client.define_pool(
        f"<pool type='dir'><name>shared</name><uuid>{pool_uuid}</uuid><target><path>/pool</path></target></pool>"
    )
    net = await client.define_network(
        f"<network><name>default</name><uuid>{net_uuid}</uuid><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await client.start_pool(pool)
    await client.start_network(net)

    # Register fake PCI and USB node devices through libvirt client.
    await client.create_node_device(_PCI_NODEDEV_XML)
    await client.create_node_device(_USB_NODEDEV_XML)

    vm_id, guest_uuid = uuid4(), uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    await client.create_pool_volume(pool_uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 30)))
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="qga-vm",
                uuid=guest_uuid,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:aa:bb:22",
                kvm=True,
            )
        )
    )
    await client.start_domain(dom)

    async def connect() -> AsyncLibvirtClient:
        return client

    def make_gd(c: AsyncLibvirtClient) -> GuestDeviceService:
        _ = c
        return GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=True)

    app = create_app(connect, AgentComponents(guest_device_factory=make_gd))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        obs = (await http.get("/v1/observation")).json()
        assert CAPABILITY_GUEST_AGENT in obs["capabilities"]
        assert CAPABILITY_HOST_DEVICES in obs["capabilities"]

        # 1. QGA inspect, freeze/thaw, ssh keys, password
        inspected = (await http.get(f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent")).json()
        assert inspected["interfaces"][0]["addresses"][0]["addr"] == "10.20.0.15"
        assert inspected["filesystems"][0]["mountpoint"] == "/"
        assert inspected["hostname"] == "qga-vm.local"
        assert inspected["os_info"]["pretty_name"] == "Ubuntu 24.04 LTS"
        assert inspected["users"][0]["username"] == "ubuntu"
        assert inspected["vcpus"]["online"] == "0-1"

        trimmed = (
            await http.post(
                f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/fstrim",
                json={"mountpoint": "/", "minimum_bytes": 4096},
            )
        ).json()
        assert trimmed["completed"] is True
        assert client.fstrim_calls == [("/", 4096)]

        synced = (await http.post(f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/time-sync")).json()
        assert synced["synced_unix_ms"] > 0
        assert len(client.time_sync_calls) == 1 and client.time_sync_calls[0][2] == 1

        vcpu_off = (
            await http.put(
                f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/vcpus",
                json={"cpus": "1", "online": False},
            )
        ).json()
        assert vcpu_off["vcpus"]["online"] == "0"
        assert client.vcpu_calls == [("1", False)]

        frz = (await http.post(f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/freeze")).json()
        assert frz["action"] == "freeze"
        assert frz["filesystem_count"] == 1
        thw = (await http.post(f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/thaw")).json()
        assert thw["action"] == "thaw"

        assert (
            await http.put(
                f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/ssh-keys",
                json={"username": "ubuntu", "keys": ["ssh-ed25519 AAAA..."], "append": True},
            )
        ).status_code == 204
        assert client.ssh_key_calls == [("ubuntu", ["ssh-ed25519 AAAA..."], 1)]

        assert (
            await http.put(
                f"{GUEST_AGENT_PATH}/{guest_uuid}/guest-agent/password",
                json={"username": "ubuntu", "password": "correct-horse-battery"},
            )
        ).status_code == 204
        assert client.password_calls == [("ubuntu", "correct-horse-battery")]

        # 2. Host device list + detach/reset + VM PCI attach/detach
        devices: list[dict[str, Any]] = (await http.get(HOST_DEVICES_PATH)).json()
        pci = next(d for d in devices if d["name"] == "pci_0000_01_00_0")
        assert pci["pci_domain"] == "0x0000"
        assert pci["pci_bus"] == "0x01"
        assert pci["iommu_group"] == 12

        act = (await http.post(f"{HOST_DEVICES_PATH}/pci_0000_01_00_0/action", json={"action": "detach"})).json()
        assert act["completed"] is True
        assert ("detach", "pci_0000_01_00_0") in client.driver_actions

        attach_body = {
            "device_type": "pci",
            "pci_domain": "0x0000",
            "pci_bus": "0x01",
            "pci_slot": "0x00",
            "pci_function": "0x0",
            "managed": True,
            "driver_name": "vfio",
        }
        assert (
            await http.post(f"{GUEST_AGENT_PATH}/{guest_uuid}/host-devices/attach", json=attach_body)
        ).status_code == 204
        updated_dom = await client.lookup_domain(guest_uuid)
        assert updated_dom.devices is not None
        assert len(updated_dom.devices.hostdevs) == 1

        assert (
            await http.post(f"{GUEST_AGENT_PATH}/{guest_uuid}/host-devices/detach", json=attach_body)
        ).status_code == 204
        detached_dom = await client.lookup_domain(guest_uuid)
        assert detached_dom.devices is not None
        assert len(detached_dom.devices.hostdevs) == 0

        # 3. Dynamic per-NIC nwfilter update via update_domain_device
        assert (
            await http.put(
                f"{GUEST_AGENT_PATH}/{guest_uuid}/nic-security",
                json={"mac_address": "52:54:00:aa:bb:22", "filter_name": "web-strict", "live": True},
            )
        ).status_code == 204
        sec_dom = await client.lookup_domain(guest_uuid)
        assert sec_dom.devices is not None
        assert sec_dom.devices.interfaces[0].filterref is not None
        assert sec_dom.devices.interfaces[0].filterref.filter == "web-strict"

    # 4. Quiesced live snapshot triggers freeze -> snapshot -> thaw
    client.frozen.clear()
    client.thawed.clear()
    lifecycle = Lifecycle(
        client,
        LifecyclePolicy(
            frozenset({pool_uuid}),
            LifecyclePermissions(allow_delete=False, allow_cleanup=False, allow_snapshots=True, allow_online_ops=True),
        ),
    )
    snap_res = await lifecycle.snapshot(
        CommandRequest(
            command_id=uuid4(),
            kind=CommandKind.SNAPSHOT_CREATE,
            node_id=uuid4(),
            project_id=uuid4(),
            vm_id=vm_id,
            libvirt_uuid=guest_uuid,
            generation=2,
            deadline_unix_ms=9_999_999_999_999,
            snapshot=SnapshotSpec(
                snapshot_id=uuid4(),
                storage_pool_uuid=pool_uuid,
                data_disk_count=0,
                has_seed=False,
                live=True,
                quiesce=True,
            ),
        )
    )
    assert snap_res.outcome is CommandOutcome.SUCCEEDED
    assert len(client.frozen) == 1
    assert len(client.thawed) == 1
