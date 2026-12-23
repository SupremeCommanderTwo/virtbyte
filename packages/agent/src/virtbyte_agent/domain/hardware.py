"""
Build a domain's definition from typed settings; shared by create and configure.

Both paths use this one builder, so a reconfigured VM is exactly what a new VM with
the same settings would be. No value here is free text: every choice is a literal of
the contract's :class:`HardwareProfile`, and every path is a volume the platform made.
"""

from dataclasses import dataclass, field
from typing import Final, Literal
from uuid import UUID

from libvirtpy.xml._shared.network import FilterRef, Vlan, VlanTag
from libvirtpy.xml._types import PresenceFlag
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.cpu import Cpu, CpuFeature, CpuModel, CpuTopology, Vcpu
from libvirtpy.xml.domain.devices import Devices
from libvirtpy.xml.domain.devices.chardev import Channel, ChannelTarget, CharDevTarget, Console, Serial
from libvirtpy.xml.domain.devices.controller import Controller, UsbController
from libvirtpy.xml.domain.devices.disk import Disk, DiskDriver, DiskTarget, FileDisk
from libvirtpy.xml.domain.devices.graphics import (
    Graphics,
    SpiceClipboard,
    SpiceFiletransfer,
    SpiceGraphics,
    VncGraphics,
)
from libvirtpy.xml.domain.devices.input import HidInput, Input
from libvirtpy.xml.domain.devices.interface import (
    Interface,
    InterfaceDriver,
    InterfaceLink,
    InterfaceMac,
    InterfaceModel,
    InterfaceMtu,
    NetworkInterface,
    NetworkSourceInfo,
)
from libvirtpy.xml.domain.devices.memballoon import Memballoon
from libvirtpy.xml.domain.devices.misc import Panic, Rng, RngBackend, RngRate, Watchdog
from libvirtpy.xml.domain.devices.sound import Sound
from libvirtpy.xml.domain.devices.tpm import EmulatorTpmBackend, Tpm
from libvirtpy.xml.domain.devices.usb import Redirdev
from libvirtpy.xml.domain.devices.video import Video, VideoModel
from libvirtpy.xml.domain.features import Apic, Features
from libvirtpy.xml.domain.memory import (
    HardLimit,
    HugePages,
    Memory,
    MemoryAccess,
    MemoryAllocation,
    MemoryBacking,
    MemorySource,
    MemTune,
    SoftLimit,
    SwapHardLimit,
)
from libvirtpy.xml.domain.numa import Numa, NumaCell
from libvirtpy.xml.domain.os import Boot, BootMenu, Os, OsType
from libvirtpy.xml.domain.storage_source import FileSource

from virtbyte_contracts.commands import ExtraNicSpec, HardwareProfile, NicModel

__all__ = [
    "ExtraInterface",
    "Layout",
    "Paths",
    "build_disk_device",
    "build_domain",
    "build_interface_device",
    "build_iso_device",
    "disk_targets",
    "domain_targets",
    "validate_layout_hardware",
    "volume_names",
]

SEED_TARGET: Final[str] = "sdz"
ISO_TARGET: Final[str] = "sdy"
RANDOM_DEVICE: Final[str] = "/dev/urandom"

DEFAULT_BUILD_ISO_DEVICE_BUS: Final = "sata"


@dataclass(frozen=True, slots=True)
class Paths:
    """
    Where the VM's volumes live on the host.
    """

    root: str
    data: list[str]
    seed: str | None = None
    iso: str | None = None
    attached: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ExtraInterface:
    """
    One additional interface attached to an approved host network.
    """

    network: str
    mac: str
    model: NicModel = "virtio"
    queues: int | None = None
    mtu: int | None = None
    link_state: Literal["up", "down"] = "up"
    vlan_id: int | None = None
    security_group: str | None = None

    @classmethod
    def from_spec(cls, network: str, nic: ExtraNicSpec) -> ExtraInterface:
        """
        Resolve the host network name into a complete interface layout.

        :param network: approved libvirt network name.
        :param nic: requested interface settings.
        :return: The host network name into a complete interface layout.
        """
        return cls(
            network=network,
            mac=nic.mac,
            model=nic.model,
            queues=nic.queues,
            mtu=nic.mtu,
            link_state=nic.link_state,
            vlan_id=nic.vlan_id,
            security_group=nic.security_group,
        )


@dataclass(frozen=True, slots=True)
class Layout:
    """
    Everything a domain definition is built from.
    """

    name: str
    uuid: UUID
    vcpus: int
    memory_mib: int
    hardware: HardwareProfile
    paths: Paths
    network: str
    mac: str
    kvm: bool
    extra_interfaces: list[ExtraInterface] = field(default_factory=list)


def volume_names(vm_id: UUID, data_disks: int, *, seed: bool) -> list[str]:
    """
    Return the names of every volume the platform creates for a VM.

    :param vm_id: the platform's VM identity.
    :param data_disks: how many data disks it has.
    :param seed: whether it has cloud-init seed media.
    :return: The names of every volume the platform creates for a VM.
    """
    names = [f"virtbyte-{vm_id}-root.qcow2"]
    names += [f"virtbyte-{vm_id}-data{n}.qcow2" for n in range(1, data_disks + 1)]
    if seed:
        names.append(f"virtbyte-{vm_id}-seed.iso")
    return names


def disk_targets(
    profile: HardwareProfile,
    data_disks: int,
    *,
    seed: bool,
    iso: bool = False,
) -> set[str]:
    """
    Return the guest device names a VM's disks have.

    :param profile: the hardware profile.
    :param data_disks: number of data disks including attached retained drives.
    :param seed: whether it has cloud-init seed media.
    :param iso: whether a read-only ISO CD-ROM is attached.
    :return: The guest device names a VM's disks have.
    """
    targets = set(_ordered_disk_targets(profile, 1 + data_disks))
    if seed:
        targets.add(SEED_TARGET)
    if iso:
        targets.add(ISO_TARGET)
    return targets


def domain_targets(domain: Domain) -> set[str]:
    """
    Return storage media targets, excluding an empty installation CD-ROM.

    :param domain: the domain.
    :return: Storage media targets, excluding an empty installation CD-ROM.
    """
    devices = domain.devices
    return {
        disk.target.dev
        for disk in (devices.disks if devices else [])
        if disk.target and not _empty_installation_drive(disk)
    }


def validate_layout_hardware(vcpus: int, memory_mib: int, hardware: HardwareProfile) -> str | None:
    """
    Check hardware settings that depend on VM sizing.

    :param vcpus: requested virtual CPU count.
    :param memory_mib: requested RAM in MiB.
    :param hardware: the hardware profile.
    :return: error text, or ``None`` if consistent.
    """
    if hardware.cpu_sockets is not None and hardware.cpu_cores is not None and hardware.cpu_threads is not None:
        total = hardware.cpu_sockets * hardware.cpu_cores * hardware.cpu_threads
        if total != vcpus:
            return f"CPU topology {hardware.cpu_sockets}x{hardware.cpu_cores}x{hardware.cpu_threads} != {vcpus} vCPUs"
    if hardware.numa_nodes is not None:
        if vcpus < hardware.numa_nodes:
            return f"vCPUs ({vcpus}) must be at least numa_nodes ({hardware.numa_nodes})"
        if memory_mib < hardware.numa_nodes:
            return f"memory_mib ({memory_mib}) must be at least numa_nodes ({hardware.numa_nodes})"
    return None


def build_domain(layout: Layout) -> Domain:
    """
    Build the domain model; libvirt never starts it.

    :param layout: the VM's identity, sizing, hardware and volumes.
    :return: The domain model; libvirt never starts it.
    """
    hardware = layout.hardware
    return Domain(
        type="kvm" if layout.kvm else "qemu",
        name=layout.name,
        uuid=str(layout.uuid),
        memory=Memory(value=layout.memory_mib, unit="MiB"),
        memtune=_memtune(hardware),
        memory_backing=_memory_backing(hardware),
        vcpu=_vcpu(layout.vcpus, hardware),
        os=_os(hardware),
        cpu=_cpu(hardware, layout.vcpus, layout.memory_mib),
        # UEFI firmware needs ACPI, and every modern guest wants both.
        features=Features(acpi=PresenceFlag(), apic=Apic()),
        devices=_devices(layout),
    )


def build_iso_device(path: str | None, *, bus: Literal["sata", "scsi"] = DEFAULT_BUILD_ISO_DEVICE_BUS) -> FileDisk:
    """
    Build the read-only installation CD-ROM, with or without media.

    :param path: resolved ISO file path, or ``None`` for an empty drive.
    :param bus: SATA for new definitions, SCSI for supported live drive attachment.
    :return: The read-only installation CD-ROM, with or without media.
    """
    return _cdrom(path, ISO_TARGET, bus)


def build_disk_device(path: str, target: str, image_format: str, hardware: HardwareProfile) -> FileDisk:
    """
    Build a hot-pluggable typed disk XML device.

    :param path: volume host path.
    :param target: guest device name (e.g. ``vdc``).
    :param image_format: volume image format (``qcow2`` or ``raw``).
    :param hardware: hardware profile supplying bus/cache/io/discard.
    :return: A hot-pluggable typed disk XML device.
    """
    return _disk(path, target, image_format, hardware)


def build_interface_device(extra: ExtraInterface) -> NetworkInterface:
    """
    Build a hot-pluggable typed network interface XML device.

    :param extra: resolved extra interface settings.
    :return: A hot-pluggable typed network interface XML device.
    """
    driver = (
        InterfaceDriver(name="vhost", queues=extra.queues)
        if extra.queues is not None and extra.model == "virtio"
        else None
    )
    mtu_elem = InterfaceMtu(size=extra.mtu) if extra.mtu is not None else None
    link = InterfaceLink(state="down") if extra.link_state == "down" else None
    vlan = Vlan(tags=[VlanTag(id=extra.vlan_id)]) if extra.vlan_id is not None else None
    filterref = FilterRef(filter=extra.security_group) if extra.security_group is not None else None

    return NetworkInterface(
        type="network",
        source=NetworkSourceInfo(network=extra.network),
        mac=InterfaceMac(address=extra.mac),
        model=InterfaceModel(type=extra.model),
        driver=driver,
        mtu=mtu_elem,
        link=link,
        vlan=vlan,
        filterref=filterref,
    )


def _ordered_disk_targets(profile: HardwareProfile, count: int) -> list[str]:
    """
    Return disk device names in attachment order starting from ``a``.

    :param profile: the hardware profile.
    :param count: total non-CDROM disk count.
    :return: Disk device names in attachment order starting from ``a``.
    """
    prefix = "vd" if profile.disk_bus == "virtio" else "sd"
    return [f"{prefix}{chr(ord('a') + index)}" for index in range(count)]


def _vcpu(vcpus: int, hardware: HardwareProfile) -> Vcpu:
    """
    Build the ``<vcpu>`` element with optional static CPU pinning.

    :param vcpus: total virtual CPUs.
    :param hardware: the hardware profile.
    :return: The ``<vcpu>`` element with optional static CPU pinning.
    """
    return Vcpu(
        value=vcpus,
        placement="static" if hardware.cpuset is not None else None,
        cpuset=hardware.cpuset,
    )


def _os(hardware: HardwareProfile) -> Os:
    """
    Build the ``<os>`` section including firmware, boot order and boot menu.

    :param hardware: the hardware profile.
    :return: The ``<os>`` section including firmware, boot order and boot menu.
    """
    return Os(
        type=OsType(value="hvm", arch="x86_64", machine="q35"),
        firmware="efi" if hardware.firmware == "efi" else None,
        boots=[Boot(dev=dev) for dev in hardware.boot_order],
        boot_menu=BootMenu(enable=True) if hardware.boot_menu else None,
    )


def _cpu(hardware: HardwareProfile, vcpus: int, memory_mib: int) -> Cpu | None:
    """
    Build ``<cpu>`` when mode, model, topology, features or NUMA are configured.

    :param hardware: the hardware profile.
    :param vcpus: total virtual CPUs.
    :param memory_mib: total memory in MiB.
    :return: ``<cpu>`` when mode, model, topology, features or NUMA are configured.
    """
    has_topology = hardware.cpu_sockets is not None
    has_numa = hardware.numa_nodes is not None
    if hardware.cpu_mode == "default" and not (has_topology or hardware.cpu_features or has_numa):
        return None

    mode: Literal["custom", "host-model", "host-passthrough"] | None = (
        None if hardware.cpu_mode == "default" else hardware.cpu_mode
    )
    model = None
    if hardware.cpu_mode == "custom" and hardware.cpu_model_name is not None:
        model = CpuModel(value=hardware.cpu_model_name)

    topology = None
    if hardware.cpu_sockets is not None and hardware.cpu_cores is not None and hardware.cpu_threads is not None:
        topology = CpuTopology(
            sockets=hardware.cpu_sockets,
            cores=hardware.cpu_cores,
            threads=hardware.cpu_threads,
        )

    features = [CpuFeature(policy=feature.policy, name=feature.name) for feature in hardware.cpu_features]
    numa = _numa(hardware.numa_nodes, vcpus, memory_mib) if hardware.numa_nodes is not None else None
    return Cpu(mode=mode, model=model, topology=topology, features=features, numa=numa)


def _numa(nodes: int, vcpus: int, memory_mib: int) -> Numa:
    """
    Partition guest vCPUs and RAM evenly across ``nodes`` NUMA cells.

    :param nodes: requested guest NUMA node count.
    :param vcpus: total vCPUs.
    :param memory_mib: total memory in MiB.
    """
    cpu_base, cpu_rem = divmod(vcpus, nodes)
    mem_base, mem_rem = divmod(memory_mib, nodes)
    cells: list[NumaCell] = []
    next_cpu = 0

    for node_index in range(nodes):
        node_cpus = cpu_base + (1 if node_index < cpu_rem else 0)
        node_mem = mem_base + (1 if node_index < mem_rem else 0)
        end_cpu = next_cpu + node_cpus - 1

        cpu_spec = str(next_cpu) if next_cpu == end_cpu else f"{next_cpu}-{end_cpu}"
        cells.append(NumaCell(id=node_index, cpus=cpu_spec, memory=node_mem, unit="MiB"))
        next_cpu = end_cpu + 1

    return Numa(cells=cells)


def _memory_backing(hardware: HardwareProfile) -> MemoryBacking | None:
    """
    Build ``<memoryBacking>`` when any non-default option is enabled.

    :param hardware: the hardware profile.
    :return: ``<memoryBacking>`` when any non-default option is enabled.
    """
    hugepages = HugePages() if hardware.memory_backing == "hugepages" else None
    source = MemorySource(type=hardware.memory_backing) if hardware.memory_backing in ("anonymous", "memfd") else None
    access = None if hardware.memory_access == "default" else MemoryAccess(mode=hardware.memory_access)
    allocation = None if hardware.memory_allocation == "default" else MemoryAllocation(mode=hardware.memory_allocation)
    nosharepages = PresenceFlag() if hardware.memory_nosharepages else None

    discard = PresenceFlag() if hardware.memory_discard else None

    if not any((hugepages, source, access, allocation, nosharepages, discard)):
        return None
    return MemoryBacking(
        hugepages=hugepages,
        nosharepages=nosharepages,
        source=source,
        access=access,
        allocation=allocation,
        discard=discard,
    )


def _memtune(hardware: HardwareProfile) -> MemTune | None:
    """
    Build ``<memtune>`` when any memory limit is specified.

    :param hardware: the hardware profile.
    :return: ``<memtune>`` when any memory limit is specified.
    """
    hard = None
    if hardware.memory_hard_limit_mib is not None:
        hard = HardLimit(value=hardware.memory_hard_limit_mib, unit="MiB")

    soft = None
    if hardware.memory_soft_limit_mib is not None:
        soft = SoftLimit(value=hardware.memory_soft_limit_mib, unit="MiB")

    swap = None
    if hardware.memory_swap_hard_limit_mib is not None:
        swap = SwapHardLimit(value=hardware.memory_swap_hard_limit_mib, unit="MiB")

    if not any((hard, soft, swap)):
        return None
    return MemTune(hard_limit=hard, soft_limit=soft, swap_hard_limit=swap)


def _devices(layout: Layout) -> Devices:
    """
    Build the guest's ``<devices>`` tree.

    :param layout: the VM's full layout.
    :return: The guest's ``<devices>`` tree.
    """
    hardware = layout.hardware
    return Devices(
        disks=_disks(layout.paths, hardware),
        interfaces=_interfaces(layout),
        controllers=_controllers(hardware),
        graphics=_graphics(hardware),
        videos=_videos(hardware),
        sounds=_sounds(hardware),
        inputs=_inputs(hardware),
        tpms=_tpms(hardware),
        watchdogs=_watchdogs(hardware),
        panics=_panics(hardware),
        rngs=[_rng(hardware)] if hardware.rng else [],
        serials=_serials(hardware),
        consoles=_consoles(hardware),
        channels=_channels(hardware),
        redirdevs=_redirdevs(hardware),
        memballoon=Memballoon(model="virtio" if hardware.balloon else "none"),
    )


def _empty_installation_drive(disk: Disk) -> bool:
    """
    Identify an empty installation drive without changing legacy provisioning confirmation.

    :param disk: a typed domain disk.
    """
    return (
        isinstance(disk, FileDisk)
        and disk.device == "cdrom"
        and disk.target is not None
        and disk.target.dev == ISO_TARGET
        and (disk.source is None or not disk.source.file)
    )


def _disks(paths: Paths, hardware: HardwareProfile) -> list[Disk]:
    """
    Build disk devices: root, owned data disks, attached retained disks and seed CD-ROM.

    :param paths: the volumes' paths.
    :param hardware: the hardware profile.
    :return: Disk devices: root, owned data disks, attached retained disks and seed CD-ROM.
    """
    sources = [paths.root, *paths.data, *paths.attached]
    targets = _ordered_disk_targets(hardware, len(sources))
    disks: list[Disk] = [
        _disk(source, target, "qcow2", hardware) for source, target in zip(sources, targets, strict=True)
    ]
    if paths.seed is not None:
        disks.append(_cdrom(paths.seed, SEED_TARGET, "sata"))

    disks.append(build_iso_device(paths.iso))
    return disks


def _disk(path: str, target: str, image_format: str, hardware: HardwareProfile) -> FileDisk:
    """
    Build one file-backed disk.

    :param path: volume path on the host.
    :param target: device name in the guest.
    :param image_format: image format libvirt should assume.
    :param hardware: hardware profile supplying the bus and IO settings.
    :return: One file-backed disk.
    """
    cache = None if hardware.disk_cache == "default" else hardware.disk_cache
    io = None if hardware.disk_io == "default" else hardware.disk_io
    discard = None if hardware.disk_discard == "default" else hardware.disk_discard
    return FileDisk(
        device="disk",
        driver=DiskDriver(name="qemu", type=image_format, cache=cache, io=io, discard=discard),
        source=FileSource(file=path),
        target=DiskTarget(dev=target, bus=hardware.disk_bus),
    )


def _cdrom(path: str | None, target: str, bus: Literal["sata", "scsi"]) -> FileDisk:
    """
    Build a read-only raw CD-ROM device.

    :param path: resolved media path or None for an empty drive.
    :param target: guest device name.
    :param bus: CD-ROM bus.
    :return: A read-only raw CD-ROM device.
    """
    return FileDisk(
        device="cdrom",
        driver=DiskDriver(name="qemu", type="raw"),
        source=FileSource(file=path) if path is not None else None,
        target=DiskTarget(dev=target, bus=bus),
        readonly=PresenceFlag(),
    )


def _interfaces(layout: Layout) -> list[Interface]:
    """
    Build the primary NIC followed by any extra NICs.

    :param layout: the VM's layout.
    :return: The primary NIC followed by any extra NICs.
    """
    primary = ExtraInterface(
        network=layout.network,
        mac=layout.mac,
        model=layout.hardware.nic_model,
        queues=layout.hardware.nic_queues,
        mtu=layout.hardware.nic_mtu,
    )
    return [build_interface_device(primary), *(build_interface_device(nic) for nic in layout.extra_interfaces)]


def _controllers(hardware: HardwareProfile) -> list[Controller]:
    """
    Add a QEMU XHCI USB controller when USB input devices or USB audio are enabled.

    :param hardware: the hardware profile.
    """
    needs_usb = (
        hardware.usb_redirect
        or hardware.sound == "usb"
        or any(device.startswith("usb-") for device in hardware.input_devices)
    )
    if not needs_usb:
        return []
    return [UsbController(type="usb", model="qemu-xhci")]


def _graphics(hardware: HardwareProfile) -> list[Graphics]:
    """
    Build VNC or SPICE display reachable only from the host itself.

    :param hardware: the hardware profile.
    :return: VNC or SPICE display reachable only from the host itself.
    """
    if hardware.graphics == "vnc":
        return [VncGraphics(type="vnc", autoport=True, listen="127.0.0.1")]
    if hardware.graphics == "spice":
        return [
            SpiceGraphics(
                type="spice",
                autoport=True,
                listen="127.0.0.1",
                clipboard=SpiceClipboard(copypaste=hardware.spice_clipboard),
                filetransfer=SpiceFiletransfer(enable=hardware.spice_filetransfer),
            )
        ]
    return []


def _serials(hardware: HardwareProfile) -> list[Serial]:
    """
    Build PTY serial port when ``serial_console`` is enabled.

    :param hardware: the hardware profile.
    :return: PTY serial port when ``serial_console`` is enabled.
    """
    if not hardware.serial_console:
        return []
    return [Serial(type="pty", target=CharDevTarget(port="0"))]


def _consoles(hardware: HardwareProfile) -> list[Console]:
    """
    Build serial-backed PTY console when ``serial_console`` is enabled.

    :param hardware: the hardware profile.
    :return: Serial-backed PTY console when ``serial_console`` is enabled.
    """
    if not hardware.serial_console:
        return []
    return [Console(type="pty", target=CharDevTarget(type="serial", port="0"))]


def _channels(hardware: HardwareProfile) -> list[Channel]:
    """
    Build SPICE agent channel for clipboard and display resize when SPICE is enabled.

    :param hardware: the hardware profile.
    :return: SPICE agent channel for clipboard and display resize when SPICE is enabled.
    """
    if hardware.graphics != "spice":
        return []
    return [Channel(type="spicevmc", target=ChannelTarget(type="virtio", name="com.redhat.spice.0"))]


def _redirdevs(hardware: HardwareProfile) -> list[Redirdev]:
    """
    Build SPICE USB redirection channels when ``usb_redirect`` is enabled.

    :param hardware: the hardware profile.
    :return: SPICE USB redirection channels when ``usb_redirect`` is enabled.
    """
    if not hardware.usb_redirect:
        return []
    return [Redirdev(bus="usb", type="spicevmc"), Redirdev(bus="usb", type="spicevmc")]


def _videos(hardware: HardwareProfile) -> list[Video]:
    """
    Build the video device, if the profile names one.

    :param hardware: the hardware profile.
    :return: The video device, if the profile names one.
    """
    model_type: Literal["virtio", "vga", "qxl"]
    if hardware.video == "virtio":
        model_type = "virtio"
    elif hardware.video == "vga":
        model_type = "vga"
    elif hardware.video == "qxl":
        model_type = "qxl"
    else:
        return []
    return [
        Video(
            model=VideoModel(
                type=model_type,
                heads=hardware.video_heads if hardware.video_heads > 1 else None,
                vram=hardware.video_vram_kib,
            )
        )
    ]


def _sounds(hardware: HardwareProfile) -> list[Sound]:
    """
    Build the emulated sound card when enabled.

    :param hardware: the hardware profile.
    :return: The emulated sound card when enabled.
    """
    if hardware.sound == "none":
        return []
    return [Sound(model=hardware.sound)]


def _inputs(hardware: HardwareProfile) -> list[Input]:
    """
    Build emulated mouse, tablet and keyboard input devices.

    :param hardware: the hardware profile.
    :return: Emulated mouse, tablet and keyboard input devices.
    """
    devices: list[Input] = []
    for item in hardware.input_devices:
        bus_raw, kind_raw = item.split("-", 1)
        bus: Literal["usb", "virtio"] = "usb" if bus_raw == "usb" else "virtio"
        if kind_raw == "tablet":
            devices.append(HidInput(type="tablet", bus=bus))
        elif kind_raw == "mouse":
            devices.append(HidInput(type="mouse", bus=bus))
        else:
            devices.append(HidInput(type="keyboard", bus=bus))
    return devices


def _tpms(hardware: HardwareProfile) -> list[Tpm]:
    """
    Build the emulated swtpm 2.0 device when enabled.

    :param hardware: the hardware profile.
    :return: The emulated swtpm 2.0 device when enabled.
    """
    if hardware.tpm == "none":
        return []
    return [
        Tpm(
            model="tpm-crb" if hardware.firmware == "efi" else "tpm-tis",
            backend=EmulatorTpmBackend(type="emulator", version="2.0", persistent_state=True),
        )
    ]


def _watchdogs(hardware: HardwareProfile) -> list[Watchdog]:
    """
    Build the hardware watchdog timer when enabled.

    :param hardware: the hardware profile.
    :return: The hardware watchdog timer when enabled.
    """
    if hardware.watchdog == "none":
        return []
    return [Watchdog(model=hardware.watchdog, action=hardware.watchdog_action)]


def _panics(hardware: HardwareProfile) -> list[Panic]:
    """
    Build the panic notification device when enabled.

    :param hardware: the hardware profile.
    :return: The panic notification device when enabled.
    """
    if hardware.panic == "none":
        return []
    return [Panic(model=hardware.panic)]


def _rng(hardware: HardwareProfile) -> Rng:
    """
    Build a virtio random number generator fed by the host's urandom.

    :param hardware: the hardware profile.
    :return: A virtio random number generator fed by the host's urandom.
    """
    rate = None
    if hardware.rng_rate_bytes is not None:
        rate = RngRate(bytes=hardware.rng_rate_bytes, period=hardware.rng_rate_period_ms)

    return Rng(
        model="virtio",
        rate=rate,
        backend=RngBackend(model="random", value=RANDOM_DEVICE),
    )
