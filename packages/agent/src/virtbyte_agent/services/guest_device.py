"""
QEMU Guest Agent, host PCI/USB passthrough, and dynamic NIC nwfilter operations.
"""

import logging
import time
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import (
    InvalidArgumentError,
    LibvirtError,
    NoDomainError,
    NoNodeDeviceError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml._base import LibvirtXmlModel
from libvirtpy.xml._shared.network import FilterRef
from libvirtpy.xml._shared.storage import HostPciAddress
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.hostdev import (
    HostdevDriver,
    PciHostdev,
    PciSource,
    UsbHostdev,
    UsbSource,
)
from libvirtpy.xml.domain.devices.interface import (
    BridgeInterface,
    BridgeSource,
    HostdevProduct,
    HostdevVendor,
    InterfaceMac,
    InterfaceModel,
    NetworkInterface,
    NetworkSourceInfo,
)
from libvirtpy.xml.nodedev.nodedev import Device, PciCapability, UsbDeviceCapability

from virtbyte_agent.domain.operation_errors import (
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
)
from virtbyte_agent.services.guest_inspect import collect_guest_details, parse_guest_vcpus
from virtbyte_contracts.guest_device import (
    GuestFilesystemSpec,
    GuestFreezeResult,
    GuestFstrimResult,
    GuestFstrimSpec,
    GuestInspectResult,
    GuestInterfaceAddressSpec,
    GuestInterfaceSpec,
    GuestPasswordSpec,
    GuestSshKeysSpec,
    GuestTimeSyncResult,
    GuestVcpuResult,
    GuestVcpuToggleSpec,
    HostDeviceActionResult,
    HostDeviceActionSpec,
    HostDeviceAttachSpec,
    HostDeviceInfo,
    NicSecurityBindSpec,
)

__all__ = ["GuestDeviceService"]

_QGA_IFACE_SOURCE: Final[int] = 1
# virErrorNumber values for unresponsive and unsynchronized guest agents.
_QGA_UNAVAILABLE_CODES = {86, 97}
_ARGUMENT_UNSUPPORTED_CODE: Final[int] = 74
LOGGER = logging.getLogger(__name__)


class GuestDeviceService:
    """
    Executes QEMU Guest Agent calls, host node-device passthrough, and NIC security binding.
    """

    def __init__(self, client: AsyncLibvirtClient, *, allow_guest_agent: bool, allow_host_devices: bool) -> None:
        """
        Initialize guest-agent and host-device operations over a writable libvirt client.

        :param client: connected libvirt client.
        :param allow_guest_agent: whether QGA endpoints are enabled on this host.
        :param allow_host_devices: whether node-device passthrough is enabled on this host.
        """
        self._client = client
        self._allow_guest_agent = allow_guest_agent
        self._allow_host_devices = allow_host_devices

    @property
    def allow_guest_agent(self) -> bool:
        """
        Return whether QEMU guest agent control is enabled.

        :return: Whether QEMU guest agent control is enabled.
        """
        return self._allow_guest_agent

    @property
    def allow_host_devices(self) -> bool:
        """
        Return whether PCI/USB host device passthrough is enabled.

        :return: Whether PCI/USB host device passthrough is enabled.
        """
        return self._allow_host_devices

    async def inspect_guest(self, vm_uuid: UUID) -> GuestInspectResult:
        """
        Inspect guest IP interfaces and mounted filesystems through QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        :raises AgentOperationError: if guest agent is disabled or the domain cannot respond.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            ifaces = await self._client.list_domain_interface_addresses(domain, source=_QGA_IFACE_SOURCE)
            fsinfos = await self._client.get_domain_fsinfo(domain)
        except LibvirtError as error:
            raise _guest_error(error, "guest agent unavailable") from error

        interfaces = [
            GuestInterfaceSpec(
                name=iface.name,
                hwaddr=iface.hwaddr,
                addresses=[
                    GuestInterfaceAddressSpec(ip_type=str(addr.type), addr=addr.addr, prefix=addr.prefix)
                    for addr in iface.addrs
                ],
            )
            for iface in ifaces
        ]
        filesystems = [GuestFilesystemSpec(mountpoint=fs.mountpoint, name=fs.name, fs_type=fs.fstype) for fs in fsinfos]
        hostname, timezone, os_info, users, guest_time, vcpus = await collect_guest_details(self._client, domain)
        return GuestInspectResult(
            vm_uuid=vm_uuid,
            interfaces=interfaces,
            filesystems=filesystems,
            hostname=hostname,
            timezone=timezone,
            os_info=os_info,
            users=users,
            guest_time=guest_time,
            vcpus=vcpus,
        )

    async def trim_filesystems(self, vm_uuid: UUID, spec: GuestFstrimSpec) -> GuestFstrimResult:
        """
        Discard unused blocks across mounted guest filesystems via QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        :param spec: optional mountpoint and minimum contiguous free range.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            await self._client.trim_domain_filesystems(domain, mount_point=spec.mountpoint, minimum=spec.minimum_bytes)
        except LibvirtError as error:
            raise _guest_error(error, "guest fstrim failed") from error

        return GuestFstrimResult(vm_uuid=vm_uuid, mountpoint=spec.mountpoint, completed=True)

    async def sync_guest_time(self, vm_uuid: UUID) -> GuestTimeSyncResult:
        """
        Synchronize the guest clock to the host UTC clock via QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)
        ns = time.time_ns()
        seconds, nsecs = ns // 1_000_000_000, ns % 1_000_000_000

        try:
            await self._client.set_domain_time(domain, seconds, nsecs, flags=1)
        except LibvirtError as error:
            raise _guest_error(error, "guest clock sync failed") from error

        return GuestTimeSyncResult(vm_uuid=vm_uuid, synced_unix_ms=ns // 1_000_000)

    async def set_guest_vcpus(self, vm_uuid: UUID, spec: GuestVcpuToggleSpec) -> GuestVcpuResult:
        """
        Bring specific guest vCPUs online or offline via QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        :param spec: CPU range expression and desired online state.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            await self._client.set_domain_guest_vcpus(domain, spec.cpus, spec.online)
            updated = await self._client.get_domain_guest_vcpus(domain)
        except LibvirtError as error:
            raise _guest_error(error, "guest vcpu toggle failed") from error

        return GuestVcpuResult(vm_uuid=vm_uuid, vcpus=parse_guest_vcpus(updated))

    async def freeze_filesystems(self, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Freeze guest filesystems in preparation for crash-consistent backup or snapshot.

        :param vm_uuid: libvirt domain UUID.
        :raises AgentOperationError: if guest agent is disabled or freeze fails.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            count = await self._client.freeze_domain_filesystems(domain)
        except LibvirtError as error:
            raise _guest_error(error, "guest freeze failed") from error

        return GuestFreezeResult(vm_uuid=vm_uuid, action="freeze", filesystem_count=count)

    async def thaw_filesystems(self, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Thaw previously frozen guest filesystems via QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        :raises AgentOperationError: if guest agent is disabled or thaw fails.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            count = await self._client.thaw_domain_filesystems(domain)
        except LibvirtError as error:
            raise _guest_error(error, "guest thaw failed") from error

        return GuestFreezeResult(vm_uuid=vm_uuid, action="thaw", filesystem_count=count)

    async def set_ssh_keys(self, vm_uuid: UUID, spec: GuestSshKeysSpec) -> None:
        """
        Inject or replace authorized SSH public keys inside a running guest.

        :param vm_uuid: libvirt domain UUID.
        :param spec: target username, SSH public keys, and append mode.
        :raises AgentOperationError: if guest agent is disabled or QGA refuses the key update.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)
        flags = 1 if spec.append else 0

        try:
            await self._client.set_domain_authorized_ssh_keys(domain, spec.username, list(spec.keys), flags=flags)
        except LibvirtError as error:
            raise _guest_error(error, "ssh key update failed") from error

    async def set_user_password(self, vm_uuid: UUID, spec: GuestPasswordSpec) -> None:
        """
        Reset an OS user password inside a running guest via QEMU Guest Agent.

        :param vm_uuid: libvirt domain UUID.
        :param spec: username and new password.
        :raises AgentOperationError: if guest agent is disabled or QGA refuses the password update.
        """
        self._require_qga()
        domain = await self._lookup_domain(vm_uuid)

        try:
            await self._client.set_domain_user_password(domain, spec.username, spec.password)
        except LibvirtError as error:
            raise _guest_error(error, "password update failed") from error

    async def list_host_devices(self, capability: str | None = None) -> list[HostDeviceInfo]:
        """
        Enumerate host PCI or USB devices exposed by libvirt.

        :param capability: optional capability filter such as ``pci`` or ``usb_device``.
        :raises AgentOperationError: if host device management is disabled.
        """
        self._require_host_devices()
        devices = await self._client.list_node_devices(capability=capability)
        return [_to_host_device_info(device) for device in devices]

    async def manage_host_device(self, device_name: str, spec: HostDeviceActionSpec) -> HostDeviceActionResult:
        """
        Detach from host kernel driver, reattach, or reset a host PCI/USB node device.

        :param device_name: libvirt node device identifier (e.g. ``pci_0000_01_00_0``).
        :param spec: requested node device driver action.
        :raises AgentOperationError: if host device management is disabled or libvirt rejects the action.
        """
        self._require_host_devices()
        try:
            if spec.action == "detach":
                await self._client.detach_node_device(device_name)
            elif spec.action == "reattach":
                await self._client.reattach_node_device(device_name)
            else:
                await self._client.reset_node_device(device_name)
        except NoNodeDeviceError as error:
            raise ResourceMissingError(str(error)) from error
        except (NotSupportedError, InvalidArgumentError, OperationInvalidError) as error:
            raise OperationConflictError(f"host device error: {error}") from error

        return HostDeviceActionResult(device_name=device_name, action=spec.action, completed=True)

    async def attach_host_device(self, vm_uuid: UUID, spec: HostDeviceAttachSpec) -> None:
        """
        Attach a PCI or USB host passthrough device to a VM using typed libvirtpy models.

        :param vm_uuid: libvirt domain UUID.
        :param spec: PCI BDF or USB vendor/product specification.
        """
        self._require_host_devices()
        domain = await self._lookup_domain(vm_uuid)
        device = _build_hostdev(spec)

        try:
            await self._client.attach_domain_device(domain, device)
        except (NotSupportedError, InvalidArgumentError, OperationInvalidError) as error:
            raise OperationConflictError(f"hostdev attach failed: {error}") from error

    async def detach_host_device(self, vm_uuid: UUID, spec: HostDeviceAttachSpec) -> None:
        """
        Detach a previously attached PCI or USB host passthrough device from a VM.

        :param vm_uuid: libvirt domain UUID.
        :param spec: PCI BDF or USB vendor/product specification.
        """
        self._require_host_devices()
        domain = await self._lookup_domain(vm_uuid)
        device = _build_hostdev(spec)

        try:
            await self._client.detach_domain_device(domain, device)
        except (NotSupportedError, InvalidArgumentError, OperationInvalidError) as error:
            raise OperationConflictError(f"hostdev detach failed: {error}") from error

    async def bind_nic_security_group(self, vm_uuid: UUID, spec: NicSecurityBindSpec) -> None:
        """
        Dynamically attach, swap, or clear a libvirt nwfilter binding on one VM NIC.

        :param vm_uuid: libvirt domain UUID.
        :param spec: target NIC MAC address, network/bridge source, and optional nwfilter name.
        """
        domain = await self._lookup_domain(vm_uuid)
        iface = _build_updated_interface(domain, spec)

        try:
            await self._client.update_domain_device(domain, iface)
        except (NotSupportedError, InvalidArgumentError, OperationInvalidError) as error:
            raise OperationConflictError(f"nic filter update failed: {error}") from error

    def _require_qga(self) -> None:
        """
        Verify QEMU Guest Agent operations are enabled on this host.
        """
        if not self._allow_guest_agent:
            raise ResourceMissingError("guest agent is not enabled on this host")

    def _require_host_devices(self) -> None:
        """
        Verify host PCI/USB passthrough operations are enabled on this host.
        """
        if not self._allow_host_devices:
            raise ResourceMissingError("host devices are not enabled on this host")

    async def _lookup_domain(self, vm_uuid: UUID) -> Domain:
        """
        Look up a domain by libvirt UUID or fail with 404.

        :param vm_uuid: libvirt domain UUID.
        """
        try:
            return await self._client.lookup_domain(vm_uuid)
        except NoDomainError as error:
            raise ResourceMissingError(str(error)) from error


def _guest_error(
    error: LibvirtError, operation: str
) -> ResourceMissingError | OperationConflictError | HypervisorError:
    """
    Translate libvirt guest agent failures into actionable messages.

    :param error: libvirt RPC failure.
    :param operation: failed guest operation.
    """
    LOGGER.warning("Guest agent operation failed: %s (libvirt code %s)", operation, error.code)
    if isinstance(error, NoDomainError):
        return ResourceMissingError("domain not found")

    if error.code == _ARGUMENT_UNSUPPORTED_CODE:
        return OperationConflictError(
            "QEMU Guest Agent is not configured for this VM, or the requested guest operation is unsupported. "
            "Check the guest agent channel and guest OS configuration."
        )

    if error.code in _QGA_UNAVAILABLE_CODES:
        return OperationConflictError(
            "QEMU Guest Agent is not responding. Ensure the VM is running and the guest agent is installed and running."
        )

    if isinstance(error, (NotSupportedError, InvalidArgumentError, OperationInvalidError)):
        return OperationConflictError(f"{operation}. Check the guest agent and VM state.")

    return HypervisorError(f"{operation}. The hypervisor could not complete the request.")


def _to_host_device_info(device: Device) -> HostDeviceInfo:
    """
    Convert a libvirt nodedev XML model into a typed host device contract.

    :param device: parsed libvirt node device description.
    """
    cap_name = device.capabilities[0].type if device.capabilities else "unknown"
    pci = next((cap for cap in device.capabilities if isinstance(cap, PciCapability)), None)
    usb = next((cap for cap in device.capabilities if isinstance(cap, UsbDeviceCapability)), None)
    parent = device.parent.value if device.parent is not None else None
    driver = device.driver.name if device.driver is not None else None

    if pci is not None:
        return HostDeviceInfo(
            name=device.name,
            capability=pci.type,
            parent=parent,
            driver=driver,
            vendor_id=pci.vendor.id,
            vendor_name=pci.vendor.value,
            product_id=pci.product.id,
            product_name=pci.product.value,
            pci_domain=f"0x{pci.domain:04x}",
            pci_bus=f"0x{pci.bus:02x}",
            pci_slot=f"0x{pci.slot:02x}",
            pci_function=f"0x{pci.function:x}",
            iommu_group=pci.iommu_group.number if pci.iommu_group is not None else None,
        )

    if usb is not None:
        return HostDeviceInfo(
            name=device.name,
            capability=usb.type,
            parent=parent,
            driver=driver,
            vendor_id=usb.vendor.id,
            vendor_name=usb.vendor.value,
            product_id=usb.product.id,
            product_name=usb.product.value,
        )

    return HostDeviceInfo(name=device.name, capability=cap_name, parent=parent, driver=driver)


def _build_hostdev(spec: HostDeviceAttachSpec) -> PciHostdev | UsbHostdev:
    """
    Validate and build a typed PCI or USB hostdev device XML element.

    :param spec: attachment or detachment specification.
    """
    if spec.device_type == "pci":
        return _build_pci_hostdev(spec)

    if not (spec.usb_vendor_id and spec.usb_product_id):
        raise InvalidOperationError(
            "USB device requires usb_vendor_id and usb_product_id",
        )

    return UsbHostdev(
        mode="subsystem",
        type="usb",
        managed=spec.managed,
        source=UsbSource(
            vendor=HostdevVendor(id=spec.usb_vendor_id),
            product=HostdevProduct(id=spec.usb_product_id),
        ),
    )


def _build_pci_hostdev(spec: HostDeviceAttachSpec) -> PciHostdev:
    """
    Validate the PCI address and build its typed host device.

    :param spec: PCI attachment or detachment specification.
    """
    if not (spec.pci_domain and spec.pci_bus and spec.pci_slot and spec.pci_function):
        raise InvalidOperationError(
            "PCI device requires pci_domain, pci_bus, pci_slot, and pci_function",
        )

    return PciHostdev(
        mode="subsystem",
        type="pci",
        managed=spec.managed,
        driver=HostdevDriver(name=spec.driver_name),
        source=PciSource(
            address=HostPciAddress(
                domain=spec.pci_domain,
                bus=spec.pci_bus,
                slot=spec.pci_slot,
                function=spec.pci_function,
            )
        ),
    )


def _build_updated_interface(domain: Domain, spec: NicSecurityBindSpec) -> LibvirtXmlModel:
    """
    Build the updated domain interface XML element carrying the new nwfilter reference.

    :param domain: target domain XML model.
    :param spec: NIC security group bind payload.
    :return: The updated domain interface XML element carrying the new nwfilter reference.
    """
    filterref = FilterRef(filter=spec.filter_name) if spec.filter_name is not None else None
    target_mac = spec.mac_address.lower()
    existing_list = domain.devices.interfaces if domain.devices is not None else []

    for existing in existing_list:
        if existing.mac is not None and (existing.mac.address or "").lower() == target_mac:
            return existing.model_copy(update={"filterref": filterref})

    if spec.network_name is not None:
        return NetworkInterface(
            type="network",
            source=NetworkSourceInfo(network=spec.network_name),
            mac=InterfaceMac(address=spec.mac_address),
            model=InterfaceModel(type="virtio"),
            filterref=filterref,
        )

    if spec.bridge is not None:
        return BridgeInterface(
            type="bridge",
            source=BridgeSource(bridge=spec.bridge),
            mac=InterfaceMac(address=spec.mac_address),
            model=InterfaceModel(type="virtio"),
            filterref=filterref,
        )

    raise ResourceMissingError(
        f"no interface with MAC {spec.mac_address} found on domain",
    )
