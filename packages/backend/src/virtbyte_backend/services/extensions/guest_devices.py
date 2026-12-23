"""
QEMU guest agent operations, host PCI/USB passthrough, and dynamic NIC security groups.
"""

from datetime import datetime
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import (
    HostDeviceConflictError,
    HostDeviceNotFoundError,
    InvalidRequestError,
    NodeUnavailableError,
    SecurityGroupNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import HostDeviceReservation
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_backend.schemas.extensions import (
    HostDeviceAttachRequest,
    HostDeviceDetachRequest,
    HostDeviceView,
    NetworkPortSecurityView,
    NicSecurityGroupUpdate,
)
from virtbyte_backend.services.extensions.port import ExtensionsSupport, to_attach_spec
from virtbyte_contracts.agent import CAPABILITY_HOST_DEVICES, CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.guest_device import HostDeviceActionSpec, HostDeviceInfo, NicSecurityBindSpec

__all__ = ["GuestAndDevicesCoordinator"]


class GuestAndDevicesCoordinator:
    """
    Coordinates host device reservations and per-NIC nwfilter bindings.
    """

    def __init__(self, repo: ExtensionsRepository, support: ExtensionsSupport, clock: Clock) -> None:
        """
        Initialise the host-device and NIC filter coordinator.

        :param repo: extensions repository.
        :param support: shared VM/node/agent guards.
        :param clock: UTC clock dependency.
        """
        self._repo = repo
        self._support = support
        self._clock = clock

    async def list_host_devices(self, node_id: UUID) -> list[HostDeviceView]:
        """
        List catalogued PCI/USB passthrough devices on a host node.

        :param node_id: host node UUID.
        :return: The list of catalogued PCI/USB passthrough devices on a host node.
        """
        await self._support.require_node(node_id)
        rows = await self._repo.list_host_devices(node_id)
        return [HostDeviceView.of(row) for row in rows]

    async def sync_host_devices(self, node_id: UUID, *, capability: str | None = None) -> list[HostDeviceView]:
        """
        Poll the host agent for PCI/USB node devices and upsert DB catalog records.

        :param node_id: host node UUID.
        :param capability: optional capability filter (``pci`` or ``usb_device``).
        """
        node = await self._support.require_node(node_id, required_capability=CAPABILITY_HOST_DEVICES)
        agent = self._support.require_agent()

        try:
            discovered = await agent.list_host_devices(
                node.endpoint, pin=node.certificate_sha256, capability=capability
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        now = self._clock()
        views: list[HostDeviceView] = []
        for item in discovered:
            row = await self._repo.find_host_device(node_id, item.name)
            if row is None:
                row = HostDeviceReservation(node_id=node_id, device_name=item.name, capability=item.capability)
                await self._repo.add_host_device(row)

            _update_host_device(row, item, now)
            views.append(HostDeviceView.of(row))

        return views

    async def manage_host_device_driver(
        self, node_id: UUID, device_name: str, spec: HostDeviceActionSpec
    ) -> HostDeviceView:
        """
        Detach from host kernel driver, reattach, or reset a catalogued host device.

        :param node_id: host node UUID.
        :param device_name: libvirt node device name.
        :param spec: driver action specification.
        """
        node = await self._support.require_node(node_id, required_capability=CAPABILITY_HOST_DEVICES)
        row = await self._repo.find_host_device(node_id, device_name)
        if row is None:
            raise HostDeviceNotFoundError(device_name)

        agent = self._support.require_agent()
        try:
            await agent.manage_host_device(
                node.endpoint, pin=node.certificate_sha256, device_name=device_name, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        if spec.action == "detach":
            row.detached_from_host = True
        elif spec.action == "reattach":
            row.detached_from_host = False

        row.updated_at = self._clock()
        return HostDeviceView.of(row)

    async def attach_vm_host_device(
        self, project_id: UUID, vm_id: UUID, body: HostDeviceAttachRequest
    ) -> HostDeviceView:
        """
        Reserve a host PCI or USB device for a VM and attach it on the host agent.

        :param project_id: owning project UUID.
        :param vm_id: target VM UUID.
        :param body: device reservation and attachment options.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_HOST_DEVICES)
        row = await self._repo.find_host_device_by_id(body.device_id)
        if row is None or row.node_id != node.id:
            raise HostDeviceNotFoundError(str(body.device_id))

        if row.vm_id is not None and row.vm_id != vm.id:
            raise HostDeviceConflictError(f"host device {row.device_name} is already assigned to another VM")

        spec = to_attach_spec(row, managed=body.managed, driver_name=body.driver_name)
        agent = self._support.require_agent()

        try:
            should_detach = body.detach_host_driver and not row.detached_from_host and spec.device_type == "pci"
            if should_detach:
                await agent.manage_host_device(
                    node.endpoint,
                    pin=node.certificate_sha256,
                    device_name=row.device_name,
                    spec=HostDeviceActionSpec(action="detach"),
                )
                row.detached_from_host = True

            await agent.attach_domain_host_device(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        row.vm_id = vm.id
        row.project_id = project_id
        row.updated_at = self._clock()
        return HostDeviceView.of(row)

    async def detach_vm_host_device(
        self, project_id: UUID, vm_id: UUID, body: HostDeviceDetachRequest
    ) -> HostDeviceView:
        """
        Detach a host PCI/USB passthrough device from a VM and release its reservation.

        :param project_id: owning project UUID.
        :param vm_id: target VM UUID.
        :param body: device release options.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_HOST_DEVICES)
        row = await self._repo.find_host_device_by_id(body.device_id)
        if row is None or row.node_id != node.id:
            raise HostDeviceNotFoundError(str(body.device_id))

        if row.vm_id != vm.id:
            raise HostDeviceNotFoundError(str(body.device_id))

        spec = to_attach_spec(row, managed=True, driver_name="vfio")
        agent = self._support.require_agent()

        try:
            await agent.detach_domain_host_device(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
            should_reattach = body.reattach_host_driver and row.detached_from_host and spec.device_type == "pci"
            if should_reattach:
                await agent.manage_host_device(
                    node.endpoint,
                    pin=node.certificate_sha256,
                    device_name=row.device_name,
                    spec=HostDeviceActionSpec(action="reattach"),
                )
                row.detached_from_host = False
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        row.vm_id = None
        row.project_id = None
        row.updated_at = self._clock()
        return HostDeviceView.of(row)

    async def list_vm_nics(self, project_id: UUID, vm_id: UUID) -> list[NetworkPortSecurityView]:
        """
        List NIC ports belonging to a VM alongside their bound security groups.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :return: The list of nIC ports belonging to a VM alongside their bound security groups.
        """
        vm = await self._repo.get_vm(project_id, vm_id)
        if vm is None:
            raise VmNotFoundError(str(vm_id))

        ports = await self._repo.list_vm_ports(project_id, vm_id)
        return [NetworkPortSecurityView.of(port) for port in ports]

    async def bind_nic_security_group(
        self, project_id: UUID, vm_id: UUID, mac: str, body: NicSecurityGroupUpdate
    ) -> NetworkPortSecurityView:
        """
        Bind, swap, or clear a project security group nwfilter on one VM NIC dynamically.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param mac: target NIC MAC address.
        :param body: desired security group name (``None`` to unbind).
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_NETWORK_ADMIN)
        port = await self._repo.find_vm_port(project_id, vm_id, mac)
        if port is None:
            raise InvalidRequestError(f"VM has no NIC with MAC {mac}")

        filter_name: str | None = None
        if body.security_group_name is not None:
            group = await self._repo.find_security_group_by_name(project_id, body.security_group_name)
            if group is None:
                raise SecurityGroupNotFoundError(body.security_group_name)

            filter_name = group.name

        network = await self._repo.get_network(port.network_id)
        spec = NicSecurityBindSpec(
            mac_address=port.mac,
            network_name=network.name if network is not None else None,
            filter_name=filter_name,
            live=body.live,
        )
        agent = self._support.require_agent()

        try:
            await agent.bind_nic_security_group(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        port.security_group_name = filter_name
        return NetworkPortSecurityView.of(port)


def _update_host_device(row: HostDeviceReservation, item: HostDeviceInfo, now: datetime) -> None:
    """
    Refresh the discovered hardware fields while preserving its reservation.

    :param row: catalogued reservation.
    :param item: discovered host device.
    :param now: observation timestamp.
    """
    row.capability = item.capability
    row.vendor_id = item.vendor_id
    row.vendor_name = item.vendor_name
    row.product_id = item.product_id

    row.product_name = item.product_name
    row.pci_domain = item.pci_domain
    row.pci_bus = item.pci_bus
    row.pci_slot = item.pci_slot

    row.pci_function = item.pci_function
    row.driver = item.driver
    row.iommu_group = item.iommu_group
    row.updated_at = now
