"""
QEMU Guest Agent coordination for VM inspection, freeze/thaw, fstrim, time sync, vCPUs, SSH keys, and passwords.
"""

from uuid import UUID

from virtbyte_backend.errors import NodeUnavailableError, SshKeyNotFoundError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_backend.schemas.extensions import GuestSshInjectRequest
from virtbyte_backend.services.extensions.port import ExtensionsSupport
from virtbyte_contracts.agent import CAPABILITY_GUEST_AGENT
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
)

__all__ = ["GuestAgentCoordinator"]


class GuestAgentCoordinator:
    """
    Coordinates QEMU Guest Agent calls against running managed VMs over mTLS.
    """

    def __init__(self, repo: ExtensionsRepository, support: ExtensionsSupport) -> None:
        """
        Initialise the guest-agent coordinator.

        :param repo: extensions repository for vault SSH key lookups.
        :param support: shared VM/node/agent guards.
        """
        self._repo = repo
        self._support = support

    async def inspect_guest(self, project_id: UUID, vm_id: UUID) -> GuestInspectResult:
        """
        Inspect live IP interfaces, filesystems, OS info, time, and vCPUs inside a VM via QGA.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.inspect_guest(node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def freeze_guest(self, project_id: UUID, vm_id: UUID) -> GuestFreezeResult:
        """
        Freeze filesystems inside a running VM via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.freeze_guest(node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def thaw_guest(self, project_id: UUID, vm_id: UUID) -> GuestFreezeResult:
        """
        Thaw frozen filesystems inside a running VM via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.thaw_guest(node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def trim_guest(self, project_id: UUID, vm_id: UUID, spec: GuestFstrimSpec) -> GuestFstrimResult:
        """
        Discard unused blocks on mounted guest filesystems via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: mountpoint and minimum threshold options.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.trim_guest_filesystems(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def sync_guest_time(self, project_id: UUID, vm_id: UUID) -> GuestTimeSyncResult:
        """
        Synchronize the guest clock to host UTC via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.sync_guest_time(node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def set_guest_vcpus(self, project_id: UUID, vm_id: UUID, spec: GuestVcpuToggleSpec) -> GuestVcpuResult:
        """
        Bring guest vCPUs online or offline inside a running guest via QGA.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: CPU range expression and target online state.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            return await agent.set_guest_vcpus(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def inject_guest_ssh_keys(self, project_id: UUID, vm_id: UUID, body: GuestSshInjectRequest) -> None:
        """
        Inject literal and/or vault-stored SSH public keys into a running guest via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param body: target guest user, key references, and append toggle.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        vault_rows = await self._repo.get_ssh_keys_by_ids(project_id, list(body.vault_key_ids))
        if len(vault_rows) != len(set(body.vault_key_ids)):
            raise SshKeyNotFoundError("one or more referenced vault SSH keys do not exist")

        combined_keys = [row.public_key for row in vault_rows] + list(body.keys)
        agent = self._support.require_agent()
        spec = GuestSshKeysSpec(username=body.username, keys=combined_keys, append=body.append)

        try:
            await agent.set_guest_ssh_keys(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

    async def set_guest_password(self, project_id: UUID, vm_id: UUID, spec: GuestPasswordSpec) -> None:
        """
        Reset a guest OS user password via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: username and new password payload.
        """
        vm, node = await self._support.vm_and_node(project_id, vm_id, required_capability=CAPABILITY_GUEST_AGENT)
        agent = self._support.require_agent()

        try:
            await agent.set_guest_password(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, spec=spec
            )
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error
