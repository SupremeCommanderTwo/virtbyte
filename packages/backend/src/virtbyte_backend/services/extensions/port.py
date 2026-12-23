"""
Agent port protocol and shared node/VM resolution guards for extension services.
"""

from typing import Literal, Protocol
from uuid import UUID

from virtbyte_backend.errors import (
    NodeNotFoundError,
    NodeUnavailableError,
    ProjectNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.models import HostDeviceReservation, ManagedVm, Node
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_contracts.guest_device import (
    GuestFreezeResult,
    GuestFstrimResult,
    GuestFstrimSpec,
    GuestInspectResult,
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

__all__ = ["ExtensionAgentPort", "ExtensionsSupport", "to_attach_spec"]


class ExtensionAgentPort(Protocol):
    """
    Agent calls required by guest agent, host device passthrough, and NIC security services.
    """

    async def inspect_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestInspectResult:
        """
        Inspect running guest network interfaces and filesystems.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        ...

    async def freeze_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Freeze guest filesystems.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        ...

    async def thaw_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Thaw guest filesystems.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        ...

    async def trim_guest_filesystems(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestFstrimSpec
    ) -> GuestFstrimResult:
        """
        Discard unused blocks across guest filesystems.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: fstrim mountpoint and minimum contiguous free bytes.
        """
        ...

    async def sync_guest_time(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestTimeSyncResult:
        """
        Synchronize the guest clock with the host UTC clock.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        ...

    async def set_guest_vcpus(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestVcpuToggleSpec
    ) -> GuestVcpuResult:
        """
        Bring guest vCPUs online or offline via QGA.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: CPU range expression and target online state.
        """
        ...

    async def set_guest_ssh_keys(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestSshKeysSpec) -> None:
        """
        Inject authorized SSH public keys into a guest.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: SSH key update specification.
        """
        ...

    async def set_guest_password(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestPasswordSpec) -> None:
        """
        Reset a guest user password.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: password reset specification.
        """
        ...

    async def list_host_devices(
        self, endpoint: str, *, pin: bytes, capability: str | None = None
    ) -> list[HostDeviceInfo]:
        """
        List host PCI or USB devices.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param capability: optional capability filter.
        :return: The list of host PCI or USB devices.
        """
        ...

    async def manage_host_device(
        self, endpoint: str, *, pin: bytes, device_name: str, spec: HostDeviceActionSpec
    ) -> HostDeviceActionResult:
        """
        Detach, reattach, or reset a host node device driver.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param device_name: libvirt node device name.
        :param spec: driver action specification.
        """
        ...

    async def attach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        """
        Attach a PCI/USB device to a VM.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: host device attachment specification.
        """
        ...

    async def detach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        """
        Detach a PCI/USB device from a VM.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: host device detachment specification.
        """
        ...

    async def bind_nic_security_group(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: NicSecurityBindSpec
    ) -> None:
        """
        Bind or clear an nwfilter security group on a VM NIC.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: NIC security group specification.
        """
        ...


class ExtensionsSupport:
    """
    Shared project, node, VM, and agent client resolution guards.
    """

    def __init__(self, repo: ExtensionsRepository, agents: ExtensionAgentPort | None) -> None:
        """
        Initialise shared extension guards.

        :param repo: extensions repository.
        :param agents: optional mTLS agent port.
        """
        self._repo = repo
        self._agents = agents

    async def require_project(self, project_id: UUID) -> None:
        """
        Verify a project exists before querying project-scoped resources.

        :param project_id: project UUID.
        """
        if await self._repo.get_project(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

    async def require_node(self, node_id: UUID, *, required_capability: str | None = None) -> Node:
        """
        Verify a node exists, is active, and optionally advertises ``required_capability``.

        :param node_id: host node UUID.
        :param required_capability: capability string required for this call.
        """
        node = await self._repo.get_node(node_id)
        if node is None:
            raise NodeNotFoundError(str(node_id))

        if node.revoked:
            raise NodeUnavailableError("node is revoked")

        missing_capability = required_capability is not None and required_capability not in node.capabilities
        if missing_capability:
            raise NodeUnavailableError(f"node lacks capability {required_capability}")

        return node

    async def vm_and_node(
        self, project_id: UUID, vm_id: UUID, *, required_capability: str | None = None
    ) -> tuple[ManagedVm, Node]:
        """
        Resolve a managed VM and validate its host node readiness.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param required_capability: capability string required on the host agent.
        """
        vm = await self._repo.get_vm(project_id, vm_id)
        if vm is None or vm.deleted_at is not None:
            raise VmNotFoundError(str(vm_id))

        node = await self.require_node(vm.node_id, required_capability=required_capability)
        return vm, node

    def require_agent(self) -> ExtensionAgentPort:
        """
        Return the mTLS agent client or raise unavailable error.

        :return: The mTLS agent client or raise unavailable error.
        """
        if self._agents is None:
            raise NodeUnavailableError("agent client is unavailable")

        return self._agents


def to_attach_spec(
    row: HostDeviceReservation,
    *,
    managed: bool,
    driver_name: Literal["vfio", "kvm"],
) -> HostDeviceAttachSpec:
    """
    Build a typed ``HostDeviceAttachSpec`` from a catalogued ``HostDeviceReservation``.

    :param row: catalogued host device ORM row.
    :param managed: libvirt managed driver flag.
    :param driver_name: PCI passthrough driver name.
    :return: A typed ``HostDeviceAttachSpec`` from a catalogued ``HostDeviceReservation``.
    """
    if row.capability == "pci":
        return HostDeviceAttachSpec(
            device_type="pci",
            pci_domain=row.pci_domain,
            pci_bus=row.pci_bus,
            pci_slot=row.pci_slot,
            pci_function=row.pci_function,
            managed=managed,
            driver_name=driver_name,
        )

    return HostDeviceAttachSpec(
        device_type="usb",
        usb_vendor_id=row.vendor_id,
        usb_product_id=row.product_id,
        managed=managed,
    )
