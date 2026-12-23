"""
QEMU Guest Agent, PCI/USB host passthrough, and dynamic NIC nwfilter routes.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from virtbyte_agent.dependencies import require_guest_device
from virtbyte_agent.services.guest_device import GuestDeviceService
from virtbyte_contracts.agent import GUEST_AGENT_PATH, HOST_DEVICES_PATH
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

__all__ = ["router"]

router = APIRouter()


@router.get(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent", response_model=GuestInspectResult)
async def inspect_guest(
    vm_uuid: UUID,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestInspectResult:
    """
    Read guest interfaces and filesystems reported by QEMU Guest Agent.

    :param vm_uuid: libvirt domain UUID.
    :param service: guest/device service.
    :return: Guest interfaces and filesystems reported by QEMU Guest Agent.
    """
    return await service.inspect_guest(vm_uuid)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/freeze", response_model=GuestFreezeResult)
async def freeze_guest_filesystems(
    vm_uuid: UUID,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestFreezeResult:
    """
    Freeze guest filesystems via QEMU Guest Agent.

    :param vm_uuid: libvirt domain UUID.
    :param service: guest/device service.
    """
    return await service.freeze_filesystems(vm_uuid)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/thaw", response_model=GuestFreezeResult)
async def thaw_guest_filesystems(
    vm_uuid: UUID,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestFreezeResult:
    """
    Thaw frozen guest filesystems via QEMU Guest Agent.

    :param vm_uuid: libvirt domain UUID.
    :param service: guest/device service.
    """
    return await service.thaw_filesystems(vm_uuid)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/fstrim", response_model=GuestFstrimResult)
async def trim_guest_filesystems(
    vm_uuid: UUID,
    body: GuestFstrimSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestFstrimResult:
    """
    Discard unused blocks inside mounted guest filesystems via QGA.

    :param vm_uuid: libvirt domain UUID.
    :param body: optional mountpoint and minimum range threshold.
    :param service: guest/device service.
    """
    return await service.trim_filesystems(vm_uuid, body)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/time-sync", response_model=GuestTimeSyncResult)
async def sync_guest_time(
    vm_uuid: UUID,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestTimeSyncResult:
    """
    Synchronize a guest's clock to the host UTC clock via QGA.

    :param vm_uuid: libvirt domain UUID.
    :param service: guest/device service.
    """
    return await service.sync_guest_time(vm_uuid)


@router.put(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/vcpus", response_model=GuestVcpuResult)
async def toggle_guest_vcpus(
    vm_uuid: UUID,
    body: GuestVcpuToggleSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> GuestVcpuResult:
    """
    Bring guest vCPUs online or offline via QEMU Guest Agent.

    :param vm_uuid: libvirt domain UUID.
    :param body: CPU mask and online state toggle.
    :param service: guest/device service.
    """
    return await service.set_guest_vcpus(vm_uuid, body)


@router.put(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/ssh-keys", status_code=204)
async def set_guest_ssh_keys(
    vm_uuid: UUID,
    body: GuestSshKeysSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> None:
    """
    Inject or overwrite authorized SSH keys in a running guest via QGA.

    :param vm_uuid: libvirt domain UUID.
    :param body: target user and keys payload.
    :param service: guest/device service.
    """
    await service.set_ssh_keys(vm_uuid, body)


@router.put(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/guest-agent/password", status_code=204)
async def set_guest_user_password(
    vm_uuid: UUID,
    body: GuestPasswordSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> None:
    """
    Reset a guest user password via QEMU Guest Agent.

    :param vm_uuid: libvirt domain UUID.
    :param body: username and new password.
    :param service: guest/device service.
    """
    await service.set_user_password(vm_uuid, body)


@router.get(HOST_DEVICES_PATH, response_model=list[HostDeviceInfo])
async def list_host_devices(
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
    capability: str | None = None,
) -> list[HostDeviceInfo]:
    """
    List host PCI or USB devices exposed by libvirt node-device API.

    :param service: guest/device service.
    :param capability: optional capability filter (``pci``, ``usb_device``).
    :return: The list of host PCI or USB devices exposed by libvirt node-device API.
    """
    return await service.list_host_devices(capability=capability)


@router.post(f"{HOST_DEVICES_PATH}/{{device_name}}/action", response_model=HostDeviceActionResult)
async def manage_host_device(
    device_name: str,
    body: HostDeviceActionSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> HostDeviceActionResult:
    """
    Detach, reattach, or reset a host node device driver binding.

    :param device_name: node device identifier.
    :param body: driver action request.
    :param service: guest/device service.
    """
    return await service.manage_host_device(device_name, body)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/host-devices/attach", status_code=204)
async def attach_domain_host_device(
    vm_uuid: UUID,
    body: HostDeviceAttachSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> None:
    """
    Attach a PCI or USB passthrough device to a domain.

    :param vm_uuid: libvirt domain UUID.
    :param body: PCI BDF or USB vendor/product specification.
    :param service: guest/device service.
    """
    await service.attach_host_device(vm_uuid, body)


@router.post(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/host-devices/detach", status_code=204)
async def detach_domain_host_device(
    vm_uuid: UUID,
    body: HostDeviceAttachSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> None:
    """
    Detach a PCI or USB passthrough device from a domain.

    :param vm_uuid: libvirt domain UUID.
    :param body: PCI BDF or USB vendor/product specification.
    :param service: guest/device service.
    """
    await service.detach_host_device(vm_uuid, body)


@router.put(f"{GUEST_AGENT_PATH}/{{vm_uuid}}/nic-security", status_code=204)
async def bind_nic_security_group(
    vm_uuid: UUID,
    body: NicSecurityBindSpec,
    service: Annotated[GuestDeviceService, Depends(require_guest_device)],
) -> None:
    """
    Update a domain NIC nwfilter security group dynamically without recreation.

    :param vm_uuid: libvirt domain UUID.
    :param body: target NIC MAC, bridge/network source, and optional nwfilter name.
    :param service: guest/device service.
    """
    await service.bind_nic_security_group(vm_uuid, body)
