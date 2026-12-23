"""
Domain XML builder tests for extended Slice 11 hardware and attached retained disks.
"""

from uuid import uuid4

from virtbyte_agent.domain.hardware import ExtraInterface, Layout, Paths, build_domain
from virtbyte_contracts.commands import CpuFeatureSpec, HardwareProfile


def test_build_domain_renders_extended_hardware_and_attached_disks() -> None:
    profile = HardwareProfile(
        firmware="efi",
        cpu_mode="custom",
        cpu_model_name="Skylake-Server",
        cpu_sockets=1,
        cpu_cores=2,
        cpu_threads=2,
        cpu_features=[CpuFeatureSpec(policy="require", name="vmx")],
        cpuset="0-3",
        numa_nodes=2,
        memory_backing="memfd",
        memory_access="shared",
        memory_allocation="immediate",
        memory_nosharepages=True,
        memory_discard=True,
        memory_soft_limit_mib=1024,
        memory_hard_limit_mib=2048,
        memory_swap_hard_limit_mib=4096,
        nic_model="virtio",
        nic_queues=4,
        nic_mtu=9000,
        disk_bus="virtio",
        disk_cache="none",
        disk_io="io_uring",
        disk_discard="unmap",
        boot_order=["cdrom", "hd"],
        boot_menu=True,
        video="virtio",
        video_heads=2,
        video_vram_kib=65536,
        graphics="vnc",
        balloon=True,
        rng=True,
        rng_rate_bytes=2048,
        rng_rate_period_ms=500,
        sound="ich9",
        input_devices=["usb-tablet", "virtio-keyboard"],
        tpm="emulator-2.0",
        watchdog="i6300esb",
        watchdog_action="poweroff",
        panic="isa",
    )
    layout = Layout(
        name="vm-hw",
        uuid=uuid4(),
        vcpus=4,
        memory_mib=2048,
        hardware=profile,
        paths=Paths(
            root="/var/lib/libvirt/images/root.qcow2",
            data=["/var/lib/libvirt/images/data1.qcow2"],
            seed="/var/lib/libvirt/images/seed.iso",
            attached=["/var/lib/libvirt/images/retained-data.qcow2"],
        ),
        network="default",
        mac="52:54:00:00:00:01",
        kvm=True,
        extra_interfaces=[
            ExtraInterface(network="default", mac="52:54:00:00:00:02", model="e1000e", mtu=1500, link_state="down")
        ],
    )

    domain = build_domain(layout)

    assert domain.vcpu is not None and domain.vcpu.placement == "static" and domain.vcpu.cpuset == "0-3"
    assert domain.cpu is not None and domain.cpu.mode == "custom"
    assert domain.cpu.model is not None and domain.cpu.model.value == "Skylake-Server"
    assert domain.cpu.topology is not None and domain.cpu.topology.cores == 2
    assert domain.cpu.numa is not None and len(domain.cpu.numa.cells) == 2
    assert domain.memory_backing is not None and domain.memory_backing.discard is not None
    assert domain.memtune is not None and domain.memtune.hard_limit is not None
    assert domain.os is not None and len(domain.os.boots) == 2 and domain.os.boot_menu is not None

    devices = domain.devices
    assert devices is not None
    assert [d.target.dev for d in devices.disks if d.target] == ["vda", "vdb", "vdc", "sdz", "sdy"]
    assert len(devices.interfaces) == 2
    assert devices.interfaces[1].link is not None and devices.interfaces[1].link.state == "down"
    assert len(devices.controllers) == 1
    assert len(devices.sounds) == 1 and devices.sounds[0].model == "ich9"
    assert len(devices.inputs) == 2
    assert len(devices.tpms) == 1 and devices.tpms[0].model == "tpm-crb"
    assert len(devices.watchdogs) == 1 and devices.watchdogs[0].action == "poweroff"
    assert len(devices.panics) == 1 and devices.panics[0].model == "isa"
    assert len(devices.rngs) == 1 and devices.rngs[0].rate is not None
