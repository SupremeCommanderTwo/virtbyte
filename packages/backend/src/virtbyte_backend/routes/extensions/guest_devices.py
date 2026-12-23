"""
HTTP routes for QEMU guest agent, host PCI/USB passthrough, and dynamic NIC security groups.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_extensions_service,
    platform_admin,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.schemas.extensions import (
    GuestSshInjectRequest,
    HostDeviceAttachRequest,
    HostDeviceDetachRequest,
    HostDeviceView,
    NetworkPortSecurityView,
    NicSecurityGroupUpdate,
)
from virtbyte_backend.services.extensions import ExtensionsService
from virtbyte_contracts.guest_device import (
    GuestFreezeResult,
    GuestFstrimResult,
    GuestFstrimSpec,
    GuestInspectResult,
    GuestPasswordSpec,
    GuestTimeSyncResult,
    GuestVcpuResult,
    GuestVcpuToggleSpec,
    HostDeviceActionSpec,
)

__all__ = ["node_extensions_router", "project_extensions_router"]

node_extensions_router = APIRouter()
project_extensions_router = APIRouter()


@project_extensions_router.get(
    "/vms/{vm_id}/guest-agent",
    response_model=GuestInspectResult,
    dependencies=[Depends(require_vm_permission("vm.view"))],
)
async def inspect_guest_agent(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestInspectResult:
    """
    Query guest IP addresses and mounted filesystems through QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: extensions service.
    """
    return await svc.inspect_guest(project_id, vm_id)


@project_extensions_router.post(
    "/vms/{vm_id}/guest-agent/freeze",
    response_model=GuestFreezeResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def freeze_guest_filesystems(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestFreezeResult:
    """
    Freeze filesystems inside a running VM via QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: extensions service.
    """
    return await svc.freeze_guest(project_id, vm_id)


@project_extensions_router.post(
    "/vms/{vm_id}/guest-agent/thaw",
    response_model=GuestFreezeResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def thaw_guest_filesystems(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestFreezeResult:
    """
    Thaw frozen filesystems inside a running VM via QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: extensions service.
    """
    return await svc.thaw_guest(project_id, vm_id)


@project_extensions_router.post(
    "/vms/{vm_id}/guest-agent/fstrim",
    response_model=GuestFstrimResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def trim_guest_filesystems(
    project_id: UUID,
    vm_id: UUID,
    body: GuestFstrimSpec,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestFstrimResult:
    """
    Run ``fstrim`` inside a running VM via QEMU guest agent to discard unused blocks.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: optional mountpoint and minimum contiguous range bytes.
    :param svc: extensions service.
    """
    return await svc.trim_guest(project_id, vm_id, body)


@project_extensions_router.post(
    "/vms/{vm_id}/guest-agent/time-sync",
    response_model=GuestTimeSyncResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def sync_guest_time(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestTimeSyncResult:
    """
    Synchronize a running guest's clock to host UTC via QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: extensions service.
    """
    return await svc.sync_guest_time(project_id, vm_id)


@project_extensions_router.put(
    "/vms/{vm_id}/guest-agent/vcpus",
    response_model=GuestVcpuResult,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def set_guest_vcpus(
    project_id: UUID,
    vm_id: UUID,
    body: GuestVcpuToggleSpec,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> GuestVcpuResult:
    """
    Bring guest vCPUs online or offline inside a running guest via QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: CPU mask and target online state.
    :param svc: extensions service.
    """
    return await svc.set_guest_vcpus(project_id, vm_id, body)


@project_extensions_router.put(
    "/vms/{vm_id}/guest-agent/ssh-keys",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def inject_guest_ssh_keys(
    project_id: UUID,
    vm_id: UUID,
    body: GuestSshInjectRequest,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> None:
    """
    Inject vault or literal SSH public keys into a running guest via QGA.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: username, keys, and append flag.
    :param svc: extensions service.
    """
    await svc.inject_guest_ssh_keys(project_id, vm_id, body)


@project_extensions_router.put(
    "/vms/{vm_id}/guest-agent/password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.guest_agent", missing_as_forbidden=True))],
)
async def set_guest_user_password(
    project_id: UUID,
    vm_id: UUID,
    body: GuestPasswordSpec,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> None:
    """
    Reset a guest user password via QEMU guest agent.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: target user and password.
    :param svc: extensions service.
    """
    await svc.set_guest_password(project_id, vm_id, body)


@node_extensions_router.get("/host-devices", dependencies=[Depends(current_principal)])
async def list_node_host_devices(
    node_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> list[HostDeviceView]:
    """
    List catalogued PCI and USB host devices on a node.

    :param node_id: host node UUID.
    :param svc: extensions service.
    :return: The list of catalogued PCI and USB host devices on a node.
    """
    return await svc.list_host_devices(node_id)


@node_extensions_router.post(
    "/host-devices/sync",
    response_model=list[HostDeviceView],
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def sync_node_host_devices(
    node_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
    capability: str | None = None,
) -> list[HostDeviceView]:
    """
    Discover PCI/USB node devices from the host agent and sync DB catalog; platform admins only.

    :param node_id: host node UUID.
    :param svc: extensions service.
    :param capability: optional capability filter (``pci``, ``usb_device``).
    """
    return await svc.sync_host_devices(node_id, capability=capability)


@node_extensions_router.post(
    "/host-devices/{device_name}/driver",
    response_model=HostDeviceView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def manage_node_host_device_driver(
    node_id: UUID,
    device_name: str,
    body: HostDeviceActionSpec,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> HostDeviceView:
    """
    Detach, reattach, or reset a host PCI/USB device driver binding; platform admins only.

    :param node_id: host node UUID.
    :param device_name: libvirt node device name.
    :param body: driver action request.
    :param svc: extensions service.
    """
    return await svc.manage_host_device_driver(node_id, device_name, body)


@project_extensions_router.post(
    "/vms/{vm_id}/host-devices/attach",
    response_model=HostDeviceView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def attach_vm_host_device(
    project_id: UUID,
    vm_id: UUID,
    body: HostDeviceAttachRequest,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> HostDeviceView:
    """
    Reserve and attach a host PCI/USB passthrough device to a VM; platform admins only.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: device reservation and attachment parameters.
    :param svc: extensions service.
    """
    return await svc.attach_vm_host_device(project_id, vm_id, body)


@project_extensions_router.post(
    "/vms/{vm_id}/host-devices/detach",
    response_model=HostDeviceView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def detach_vm_host_device(
    project_id: UUID,
    vm_id: UUID,
    body: HostDeviceDetachRequest,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> HostDeviceView:
    """
    Detach a host passthrough device from a VM and release its reservation; platform admins only.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: detachment options.
    :param svc: extensions service.
    """
    return await svc.detach_vm_host_device(project_id, vm_id, body)


@project_extensions_router.get(
    "/vms/{vm_id}/nics",
    response_model=list[NetworkPortSecurityView],
    dependencies=[Depends(require_vm_permission("vm.view"))],
)
async def list_vm_nics(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> list[NetworkPortSecurityView]:
    """
    List VM network ports and their bound nwfilter security group names.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: extensions service.
    :return: The list of vM network ports and their bound nwfilter security group names.
    """
    return await svc.list_vm_nics(project_id, vm_id)


@project_extensions_router.put(
    "/vms/{vm_id}/nics/{mac}/security-group",
    response_model=NetworkPortSecurityView,
    dependencies=[
        Depends(require_csrf),
        Depends(require_vm_permission("security_group.manage", missing_as_forbidden=True)),
    ],
)
async def bind_vm_nic_security_group(
    project_id: UUID,
    vm_id: UUID,
    mac: str,
    body: NicSecurityGroupUpdate,
    svc: Annotated[ExtensionsService, Depends(get_extensions_service)],
) -> NetworkPortSecurityView:
    """
    Bind, swap, or clear a project security group filter on one VM NIC.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param mac: NIC MAC address.
    :param body: target security group name (``None`` to clear).
    :param svc: extensions service.
    """
    return await svc.bind_nic_security_group(project_id, vm_id, mac, body)
