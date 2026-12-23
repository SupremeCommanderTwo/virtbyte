"""
Guest-agent, host-device passthrough, and NIC security-group RPC methods for ``AgentClient``.
"""

from uuid import UUID

import httpx

from virtbyte_backend.integrations.agent.base import AgentAddress, AgentClientBase, RpcRequest, RpcResponse
from virtbyte_backend.integrations.agent.transport import AgentError, error_summary
from virtbyte_contracts.agent import GUEST_AGENT_PATH, HOST_DEVICES_PATH, SCREENSHOT_PATH
from virtbyte_contracts.console import DEFAULT_SCREEN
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

__all__ = ["GuestAgentMixin"]


class GuestAgentMixin(AgentClientBase):
    """
    Agent calls for QEMU guest agent, PCI/USB passthrough, and NIC security binding.
    """

    async def inspect_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestInspectResult:
        """
        Inspect running guest network interfaces and filesystems via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent"),
            RpcResponse(GuestInspectResult, "guest inspect result"),
        )

    async def freeze_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Freeze guest filesystems through QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/freeze"),
            RpcResponse(GuestFreezeResult, "guest freeze result"),
        )

    async def thaw_guest(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestFreezeResult:
        """
        Thaw frozen guest filesystems through QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/thaw"),
            RpcResponse(GuestFreezeResult, "guest thaw result"),
        )

    async def trim_guest_filesystems(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestFstrimSpec
    ) -> GuestFstrimResult:
        """
        Discard unused blocks across mounted guest filesystems via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: optional mountpoint and minimum contiguous free range.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/fstrim", body=spec.model_dump_json()),
            RpcResponse(GuestFstrimResult, "guest fstrim result"),
        )

    async def sync_guest_time(self, endpoint: str, *, pin: bytes, vm_uuid: UUID) -> GuestTimeSyncResult:
        """
        Synchronize the guest RTC clock to host UTC via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/time-sync"),
            RpcResponse(GuestTimeSyncResult, "guest time sync result"),
        )

    async def set_guest_vcpus(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestVcpuToggleSpec
    ) -> GuestVcpuResult:
        """
        Online or offline guest vCPUs via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: CPU range expression and online toggle.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("PUT", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/vcpus", body=spec.model_dump_json()),
            RpcResponse(GuestVcpuResult, "guest vcpu toggle result"),
        )

    async def set_guest_ssh_keys(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestSshKeysSpec) -> None:
        """
        Inject authorized SSH public keys into a running guest via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: SSH keys specification.
        """
        await self._send(
            AgentAddress(endpoint, pin),
            RpcRequest("PUT", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/ssh-keys", body=spec.model_dump_json()),
        )

    async def set_guest_password(self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: GuestPasswordSpec) -> None:
        """
        Set a guest OS user password via QEMU guest agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: user password reset specification.
        """
        await self._send(
            AgentAddress(endpoint, pin),
            RpcRequest("PUT", f"{GUEST_AGENT_PATH}/{vm_uuid}/guest-agent/password", body=spec.model_dump_json()),
        )

    async def list_host_devices(
        self, endpoint: str, *, pin: bytes, capability: str | None = None
    ) -> list[HostDeviceInfo]:
        """
        Discover PCI/USB host devices on an enrolled host agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param capability: optional capability filter.
        """
        params = {"capability": capability} if capability else None
        return await self._request_list(
            AgentAddress(endpoint, pin),
            RpcRequest("GET", HOST_DEVICES_PATH, params=params),
            RpcResponse(list[HostDeviceInfo], "host devices list"),
        )

    async def manage_host_device(
        self, endpoint: str, *, pin: bytes, device_name: str, spec: HostDeviceActionSpec
    ) -> HostDeviceActionResult:
        """
        Detach, reattach, or reset a host node device driver binding.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param device_name: node device name.
        :param spec: action request.
        """
        return await self._request_model(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{HOST_DEVICES_PATH}/{device_name}/action", body=spec.model_dump_json()),
            RpcResponse(HostDeviceActionResult, "host device action result"),
        )

    async def attach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        """
        Attach a PCI or USB passthrough device to a VM on a host agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: host device attachment spec.
        """
        await self._send(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/host-devices/attach", body=spec.model_dump_json()),
        )

    async def detach_domain_host_device(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: HostDeviceAttachSpec
    ) -> None:
        """
        Detach a PCI or USB passthrough device from a VM on a host agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: host device attachment spec.
        """
        await self._send(
            AgentAddress(endpoint, pin),
            RpcRequest("POST", f"{GUEST_AGENT_PATH}/{vm_uuid}/host-devices/detach", body=spec.model_dump_json()),
        )

    async def bind_nic_security_group(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, spec: NicSecurityBindSpec
    ) -> None:
        """
        Update a VM NIC nwfilter security group dynamically through the host agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param spec: NIC MAC and target nwfilter binding spec.
        """
        await self._send(
            AgentAddress(endpoint, pin),
            RpcRequest("PUT", f"{GUEST_AGENT_PATH}/{vm_uuid}/nic-security", body=spec.model_dump_json()),
        )

    async def vm_screenshot(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, screen: int = DEFAULT_SCREEN
    ) -> tuple[bytes, str]:
        """
        Capture a live PNG/image screenshot for ``vm_uuid`` from a console-capable host agent.

        :param endpoint: host agent origin URL.
        :param pin: SHA-256 certificate pin.
        :param vm_uuid: domain libvirt UUID.
        :param screen: display screen index.
        :raises AgentError: if the screenshot request fails or exceeds 16 MiB.
        """
        client = await self._client(endpoint, pin)
        url = f"{endpoint.rstrip('/')}{SCREENSHOT_PATH}/{vm_uuid}/screenshot"
        try:
            response = await client.get(url, params={"screen": str(screen)})
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise AgentError(f"screenshot request failed: {error_summary(error)}") from error

        if len(response.content) > 16 << 20:
            raise AgentError("agent screenshot exceeded 16 MiB limit")

        content_type = response.headers.get("content-type", "image/png").split(";")[0].strip() or "image/png"
        return response.content, content_type
