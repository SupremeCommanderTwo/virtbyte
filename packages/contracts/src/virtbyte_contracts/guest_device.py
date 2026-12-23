"""
Typed contracts for QEMU Guest Agent operations, PCI/USB host passthrough, and dynamic NIC filters.
"""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

__all__ = [
    "GuestFilesystemSpec",
    "GuestFreezeResult",
    "GuestFstrimResult",
    "GuestFstrimSpec",
    "GuestInspectResult",
    "GuestInterfaceAddressSpec",
    "GuestInterfaceSpec",
    "GuestOsInfo",
    "GuestPasswordSpec",
    "GuestSshKeysSpec",
    "GuestTimeInfo",
    "GuestTimeSyncResult",
    "GuestUserSession",
    "GuestVcpuInfo",
    "GuestVcpuResult",
    "GuestVcpuToggleSpec",
    "HostDeviceActionResult",
    "HostDeviceActionSpec",
    "HostDeviceAttachSpec",
    "HostDeviceInfo",
    "NicSecurityBindSpec",
]

_SAFE_NAME: Final[str] = r"^[a-zA-Z0-9._-]+$"
_HEX_ID: Final[str] = r"^0x[0-9a-fA-F]{1,4}$"
_HEX_PCI_DOMAIN: Final[str] = r"^0x[0-9a-fA-F]{4}$"
_HEX_PCI_BYTE: Final[str] = r"^0x[0-9a-fA-F]{2}$"
_HEX_PCI_FUNC: Final[str] = r"^0x[0-7]$"
_NWFILTER_NAME: Final[str] = r"^[a-zA-Z0-9._-]+$"
_MAC_PATTERN: Final[str] = r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$"


class _GuestDeviceModel(BaseModel):
    """
    Strict base model for guest-agent, host-device, and NIC security contracts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class GuestInterfaceAddressSpec(_GuestDeviceModel):
    """
    One IP address reported by the guest agent on a guest interface.
    """

    ip_type: str
    addr: str
    prefix: int


class GuestInterfaceSpec(_GuestDeviceModel):
    """
    One network interface reported by the QEMU guest agent.
    """

    name: str
    hwaddr: str | None = None
    addresses: list[GuestInterfaceAddressSpec] = Field(default_factory=list)


class GuestFilesystemSpec(_GuestDeviceModel):
    """
    One mounted filesystem reported by the QEMU guest agent.
    """

    mountpoint: str
    name: str
    fs_type: str
    total_bytes: int | None = None
    used_bytes: int | None = None


class GuestOsInfo(_GuestDeviceModel):
    """
    Guest OS and kernel identity reported by QEMU guest agent.
    """

    name: str | None = None
    pretty_name: str | None = None
    version: str | None = None
    kernel_release: str | None = None
    machine: str | None = None


class GuestUserSession(_GuestDeviceModel):
    """
    Active logged-in OS user session reported by QEMU guest agent.
    """

    username: str
    domain: str | None = None
    login_time_unix_ms: int | None = None


class GuestTimeInfo(_GuestDeviceModel):
    """
    Guest clock timestamp vs host UTC clock in Unix milliseconds.
    """

    guest_unix_ms: int
    host_unix_ms: int
    offset_ms: int


class GuestVcpuInfo(_GuestDeviceModel):
    """
    Guest-visible vCPU online and offlinable CPU masks reported by QEMU guest agent.
    """

    online: str | None = None
    offlinable: str | None = None


class GuestInspectResult(_GuestDeviceModel):
    """
    Combined network interfaces, filesystems, OS identity, users, time and vCPUs from QEMU guest agent.
    """

    vm_uuid: UUID
    interfaces: list[GuestInterfaceSpec] = Field(default_factory=list)
    filesystems: list[GuestFilesystemSpec] = Field(default_factory=list)
    hostname: str | None = None
    timezone: str | None = None
    os_info: GuestOsInfo | None = None
    users: list[GuestUserSession] = Field(default_factory=list)
    guest_time: GuestTimeInfo | None = None
    vcpus: GuestVcpuInfo | None = None


class GuestFstrimSpec(_GuestDeviceModel):
    """
    Request to discard unused filesystem blocks inside a running guest via ``fstrim``.
    """

    mountpoint: Annotated[str | None, Field(default=None, min_length=1, max_length=256)]
    minimum_bytes: int = Field(default=0, ge=0)


class GuestFstrimResult(_GuestDeviceModel):
    """
    Outcome of running ``trim_domain_filesystems`` via QEMU guest agent.
    """

    vm_uuid: UUID
    mountpoint: str | None = None
    completed: bool = True


class GuestTimeSyncResult(_GuestDeviceModel):
    """
    Outcome of synchronizing a running guest's clock to the host UTC clock via QGA.
    """

    vm_uuid: UUID
    synced_unix_ms: int


class GuestVcpuToggleSpec(_GuestDeviceModel):
    """
    Online or offline specific guest vCPUs via QEMU guest agent.
    """

    cpus: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[0-9]+([-,][0-9]+)*$")]
    online: bool


class GuestVcpuResult(_GuestDeviceModel):
    """
    Updated guest vCPU online state reported by QEMU guest agent.
    """

    vm_uuid: UUID
    vcpus: GuestVcpuInfo


class GuestFreezeResult(_GuestDeviceModel):
    """
    Result of freezing or thawing mounted guest filesystems via QEMU guest agent.
    """

    vm_uuid: UUID
    action: Literal["freeze", "thaw"]
    filesystem_count: int


class GuestSshKeysSpec(_GuestDeviceModel):
    """
    Authorized SSH public keys payload to push into a running guest via QGA.
    """

    username: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=_SAFE_NAME)]
    keys: Annotated[list[Annotated[str, Field(min_length=8, max_length=4096)]], Field(max_length=64)]
    append: bool = False


class GuestPasswordSpec(_GuestDeviceModel):
    """
    User password reset payload executed in-guest via QEMU guest agent.
    """

    username: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=_SAFE_NAME)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class HostDeviceInfo(_GuestDeviceModel):
    """
    Observed host PCI or USB device discovered via libvirt node-device API.
    """

    name: Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=_SAFE_NAME)]
    capability: str
    parent: str | None = None
    driver: str | None = None
    vendor_id: str | None = None
    vendor_name: str | None = None
    product_id: str | None = None
    product_name: str | None = None
    pci_domain: str | None = None
    pci_bus: str | None = None
    pci_slot: str | None = None
    pci_function: str | None = None
    iommu_group: int | None = None


class HostDeviceActionSpec(_GuestDeviceModel):
    """
    Host driver action requested for a discovered node device.
    """

    action: Literal["detach", "reattach", "reset"]


class HostDeviceActionResult(_GuestDeviceModel):
    """
    Outcome of detaching, reattaching, or resetting a host device.
    """

    device_name: str
    action: Literal["detach", "reattach", "reset"]
    completed: bool


class HostDeviceAttachSpec(_GuestDeviceModel):
    """
    Typed PCI or USB host device attachment/detachment specification for a domain.
    """

    device_type: Literal["pci", "usb"]
    pci_domain: Annotated[str, StringConstraints(pattern=_HEX_PCI_DOMAIN)] | None = None
    pci_bus: Annotated[str, StringConstraints(pattern=_HEX_PCI_BYTE)] | None = None
    pci_slot: Annotated[str, StringConstraints(pattern=_HEX_PCI_BYTE)] | None = None
    pci_function: Annotated[str, StringConstraints(pattern=_HEX_PCI_FUNC)] | None = None
    usb_vendor_id: Annotated[str, StringConstraints(pattern=_HEX_ID)] | None = None
    usb_product_id: Annotated[str, StringConstraints(pattern=_HEX_ID)] | None = None
    managed: bool = True
    driver_name: Literal["vfio", "kvm"] = "vfio"
    live: bool = False


class NicSecurityBindSpec(_GuestDeviceModel):
    """
    Live or persistent NIC nwfilter update specification for a VM interface.
    """

    mac_address: Annotated[str, StringConstraints(pattern=_MAC_PATTERN)]
    bridge: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=_SAFE_NAME)] | None = None
    network_name: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=_SAFE_NAME)] | None = None
    filter_name: Annotated[str, StringConstraints(min_length=1, max_length=96, pattern=_NWFILTER_NAME)] | None = None
    live: bool = True
