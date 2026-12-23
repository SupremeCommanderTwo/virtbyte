"""
Agent module tests for Slices 19 (online ops & live snapshots), 25 (host lifecycle), and 26 (SPICE & serial).
"""

from pathlib import Path
from uuid import UUID, uuid4

import httpx
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume

from packages.agent.tests.unit.command_support import make_command
from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_contracts.agent import (
    CAPABILITY_CONSOLE_SERIAL,
    CAPABILITY_CONSOLE_SPICE,
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_ONLINE_OPS,
    HOST_EVACUATE_PATH,
    HOST_PATCH_PATH,
)
from virtbyte_contracts.commands import (
    CommandKind,
    CommandOutcome,
    DiskResizeSpec,
    ExtraNicSpec,
    HardwareProfile,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    SnapshotSpec,
    VmCloneSpec,
)
from virtbyte_contracts.console import ConsoleGrant


class _MemReadStream:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0

    async def read(self, n: int) -> bytes:
        chunk = self._payload[self._offset : self._offset + n]
        self._offset += len(chunk)
        return chunk

    async def close(self) -> None:
        return None


class _MemWriteStream:
    def __init__(self, store: dict[tuple[str, str], bytes], pool_uuid: UUID, vol_name: str) -> None:
        self._buf = bytearray()
        self._store = store
        self._pool = str(pool_uuid)
        self._name = vol_name

    async def write(self, chunk: bytes) -> None:
        self._buf.extend(chunk)

    async def close(self) -> None:
        self._store[(self._pool, self._name)] = bytes(self._buf)


def test_build_domain_spice_serial_clipboard_usb_redirect() -> None:
    vm_uuid = uuid4()
    hw = HardwareProfile(
        graphics="spice",
        video="qxl",
        serial_console=True,
        spice_clipboard=True,
        spice_filetransfer=True,
        usb_redirect=True,
    )
    domain = build_domain(
        Layout(
            name="spice-vm",
            uuid=vm_uuid,
            vcpus=2,
            memory_mib=512,
            hardware=hw,
            paths=Paths(root="/pool/root.qcow2", data=[]),
            network="default",
            mac="52:54:00:aa:bb:cc",
            kvm=True,
        )
    )
    assert domain.devices is not None
    assert len(domain.devices.graphics) == 1
    assert domain.devices.graphics[0].type == "spice"
    assert len(domain.devices.serials) == 1
    assert len(domain.devices.consoles) == 1
    assert any(dev.type == "spicevmc" for dev in domain.devices.redirdevs)
    assert any(ctrl.type == "usb" for ctrl in domain.devices.controllers)


async def test_online_ops_hotplug_resize_clone_and_live_snapshot() -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    pool_uuid = UUID("11111111-1111-1111-1111-111111111111")
    net_uuid = UUID("22222222-2222-2222-2222-222222222222")
    pool = await client.define_pool(
        f"<pool type='dir'><name>default</name><uuid>{pool_uuid}</uuid><target><path>/pool</path></target></pool>"
    )
    net = await client.define_network(
        f"<network><name>default</name><uuid>{net_uuid}</uuid><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await client.start_pool(pool)
    await client.start_network(net)

    vm_id, guest_uuid = uuid4(), uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    vol_bytes: dict[tuple[str, str], bytes] = {(str(pool_uuid), root_vol): b"ROOT" * 64}

    await client.create_pool_volume(pool_uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 30)))
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="live-vm",
                uuid=guest_uuid,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:11:22:33",
                kvm=True,
            )
        )
    )
    await client.start_domain(dom)

    calls: list[tuple[str, object]] = []

    async def mock_set_vcpus(_d: object, count: int) -> None:
        calls.append(("set_vcpus", count))

    async def mock_set_mem(_d: object, kib: int) -> None:
        calls.append(("set_memory_kib", kib))

    async def mock_attach(_d: object, dev: object, **_kw: object) -> None:
        calls.append(("attach", type(dev).__name__))

    async def mock_detach(_d: object, dev: object, **_kw: object) -> None:
        calls.append(("detach", type(dev).__name__))

    async def mock_block_resize(_d: object, target_dev: str, size: int) -> None:
        calls.append(("block_resize", (target_dev, size)))

    async def mock_vol_resize(_p: object, vol: str, size: int) -> None:
        calls.append(("vol_resize", (vol, size)))

    async def mock_download(pool_ref: object, vol_name: object, *_a: object, **_kw: object) -> _MemReadStream:
        return _MemReadStream(vol_bytes[(str(pool_ref), str(vol_name))])

    async def mock_upload(pool_ref: object, vol_name: object, *_a: object, **_kw: object) -> _MemWriteStream:
        return _MemWriteStream(vol_bytes, UUID(str(pool_ref)), str(vol_name))

    async def mock_snap_create(_d: object, snap: object, **_kw: object) -> object:
        calls.append(("snapshot", snap))
        return snap

    async def mock_vol_path(_p: object, vol: object) -> str:
        return f"/pool/{vol}"

    for name, fn in (
        ("set_domain_vcpus", mock_set_vcpus),
        ("set_domain_memory", mock_set_mem),
        ("attach_domain_device", mock_attach),
        ("detach_domain_device", mock_detach),
        ("resize_domain_block", mock_block_resize),
        ("resize_pool_volume", mock_vol_resize),
        ("download_pool_volume", mock_download),
        ("upload_pool_volume", mock_upload),
        ("create_domain_snapshot", mock_snap_create),
        ("get_pool_volume_path", mock_vol_path),
    ):
        setattr(client, name, fn)

    lifecycle = Lifecycle(
        client,
        LifecyclePolicy(
            frozenset({pool_uuid}),
            LifecyclePermissions(allow_delete=False, allow_cleanup=False, allow_snapshots=True, allow_online_ops=True),
            networks=frozenset({net_uuid}),
        ),
    )
    assert CAPABILITY_ONLINE_OPS in lifecycle.capabilities

    res_hp = await lifecycle.hot_plug_cpu_mem(
        make_command(
            CommandKind.HOT_PLUG_CPU_MEM,
            vm_id,
            guest_uuid,
            hot_plug_cpu_mem=HotPlugCpuMemSpec(vcpus=4, memory_mib=1024),
        )
    )
    assert res_hp.outcome is CommandOutcome.SUCCEEDED
    assert ("set_vcpus", 4) in calls and ("set_memory_kib", 1024 * 1024) in calls

    data_vol = f"virtbyte-{vm_id}-data1.qcow2"
    res_disk_att = await lifecycle.hot_plug_device(
        make_command(
            CommandKind.HOT_PLUG_DEVICE,
            vm_id,
            guest_uuid,
            hot_plug_device=HotPlugDeviceSpec(
                action="attach_disk",
                storage_pool_uuid=pool_uuid,
                volume_name=data_vol,
                size_gib=2,
                target_dev="vdb",
            ),
        )
    )
    assert res_disk_att.outcome is CommandOutcome.SUCCEEDED
    assert any(k == "attach" and "Disk" in str(v) for k, v in calls)

    res_nic_att = await lifecycle.hot_plug_device(
        make_command(
            CommandKind.HOT_PLUG_DEVICE,
            vm_id,
            guest_uuid,
            hot_plug_device=HotPlugDeviceSpec(
                action="attach_nic",
                nic=ExtraNicSpec(slot=1, network_uuid=net_uuid, mac="52:54:00:aa:aa:01"),
            ),
        )
    )
    assert res_nic_att.outcome is CommandOutcome.SUCCEEDED
    assert any(k == "attach" and "Interface" in str(v) for k, v in calls)

    res_resize = await lifecycle.resize_disk(
        make_command(
            CommandKind.DISK_RESIZE,
            vm_id,
            guest_uuid,
            disk_resize=DiskResizeSpec(
                storage_pool_uuid=pool_uuid, volume_name=root_vol, target_dev="vda", new_capacity_bytes=5 << 30
            ),
        )
    )
    assert res_resize.outcome is CommandOutcome.SUCCEEDED
    assert ("block_resize", ("vda", 5 << 30)) in calls

    res_snap = await lifecycle.snapshot(
        make_command(
            CommandKind.SNAPSHOT_CREATE,
            vm_id,
            guest_uuid,
            snapshot=SnapshotSpec(
                snapshot_id=uuid4(),
                storage_pool_uuid=pool_uuid,
                data_disk_count=0,
                has_seed=False,
                live=True,
                include_memory=True,
            ),
        )
    )
    assert res_snap.outcome is CommandOutcome.SUCCEEDED
    snap_obj = next(val for key_name, val in calls if key_name == "snapshot")
    assert getattr(getattr(snap_obj, "memory", None), "snapshot", None) == "internal"

    linked_vm_id = uuid4()
    res_linked = await lifecycle.clone_vm(
        make_command(
            CommandKind.VM_CLONE,
            linked_vm_id,
            linked_vm_id,
            vm_clone=VmCloneSpec(
                source_vm_id=vm_id,
                source_root_volume=root_vol,
                source_pool_uuid=pool_uuid,
                target_name="linked-copy",
                target_pool_uuid=pool_uuid,
                network_uuid=net_uuid,
                mac="52:54:00:cc:dd:ee",
                vcpus=2,
                memory_mib=512,
                disk_gib=2,
                linked=True,
            ),
        )
    )
    assert res_linked.outcome is CommandOutcome.SUCCEEDED
    cloned_dom = await client.lookup_domain(linked_vm_id)
    assert cloned_dom is not None

    full_vm_id = uuid4()
    res_full = await lifecycle.clone_vm(
        make_command(
            CommandKind.VM_CLONE,
            full_vm_id,
            full_vm_id,
            vm_clone=VmCloneSpec(
                source_vm_id=vm_id,
                source_root_volume=root_vol,
                source_pool_uuid=pool_uuid,
                target_name="full-copy",
                target_pool_uuid=pool_uuid,
                network_uuid=net_uuid,
                mac="52:54:00:cc:dd:ef",
                vcpus=2,
                memory_mib=512,
                disk_gib=2,
                linked=False,
            ),
        )
    )
    assert res_full.outcome is CommandOutcome.SUCCEEDED
    assert vol_bytes[(str(pool_uuid), f"virtbyte-{full_vm_id}-root.qcow2")] == b"ROOT" * 64


async def test_host_lifecycle_evacuate_patches_and_console_capabilities(tmp_path: Path) -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    guest_uuid = uuid4()
    await client.define_domain(
        f"<domain type='kvm'><name>guest-drain</name><uuid>{guest_uuid}</uuid>"
        "<memory unit='MiB'>128</memory><vcpu>1</vcpu><os><type>hvm</type></os></domain>"
    )
    await client.start_domain(guest_uuid)

    async def mock_driver() -> str:
        return "QEMU"

    async def mock_lib_ver() -> int:
        return 10010000

    async def mock_hv_ver() -> int:
        return 9001000

    client.get_driver_type = mock_driver  # type: ignore[method-assign]
    client.get_library_version = mock_lib_ver  # type: ignore[method-assign]
    client.get_version = mock_hv_ver  # type: ignore[method-assign]

    journal = CommandJournal(tmp_path / "ops")
    node_id = uuid4()

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(
        client_factory,
        AgentComponents(
            executor_factory=lambda c: CommandExecutor(c, journal, CommandPolicy(node_id)),
            console_factory=lambda c, ex: ConsoleRelay(c, ex.journal, node_id),
            host_lifecycle_factory=HostLifecycleService,
        ),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        obs = (await http.get("/v1/observation")).json()
        assert CAPABILITY_HOST_LIFECYCLE in obs["capabilities"]
        assert CAPABILITY_CONSOLE_SPICE in obs["capabilities"]
        assert CAPABILITY_CONSOLE_SERIAL in obs["capabilities"]

        dry = await http.post(HOST_EVACUATE_PATH, json={"dry_run": True, "timeout_seconds": 10})
        assert dry.status_code == 200
        assert dry.json()["remaining_running"] == [str(guest_uuid)]

        real = await http.post(HOST_EVACUATE_PATH, json={"dry_run": False, "timeout_seconds": 10})
        assert real.status_code == 200
        assert real.json()["maintenance_ready"] is True
        assert str(guest_uuid) in real.json()["drained_vms"]

        patches = await http.get(HOST_PATCH_PATH)
        assert patches.status_code == 200 and patches.json()["driver"] == "QEMU"

        staged = await http.post(HOST_PATCH_PATH, json={"stage": "stage", "notes": "window-1"})
        assert staged.status_code == 200 and staged.json()["stage"] == "stage"

    # Console protocol validation
    grant_spice = ConsoleGrant(
        session_id=uuid4(),
        node_id=node_id,
        project_id=uuid4(),
        vm_id=uuid4(),
        libvirt_uuid=guest_uuid,
        generation=1,
        protocol="spice",
        expires_unix_ms=9_999_999_999_999,
    )
    assert grant_spice.protocol == "spice"
