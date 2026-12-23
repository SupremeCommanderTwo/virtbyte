"""
Facade service for QGA, PCI/USB host passthrough, S3 backup replication, NIC filters, SSH vault & snippets.
"""

from dataclasses import dataclass, field
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_backend.schemas.extensions import (
    BackupReplicateRequest,
    BackupReplicationResult,
    BackupTargetCreate,
    BackupTargetView,
    CloudInitSnippetCreate,
    CloudInitSnippetView,
    GuestSshInjectRequest,
    HostDeviceAttachRequest,
    HostDeviceDetachRequest,
    HostDeviceView,
    NetworkPortSecurityView,
    NicSecurityGroupUpdate,
    SshKeyCreate,
    SshKeyView,
)
from virtbyte_backend.services.extensions.backup_vault import BackupAndVaultCoordinator
from virtbyte_backend.services.extensions.guest_agent import GuestAgentCoordinator
from virtbyte_backend.services.extensions.guest_devices import GuestAndDevicesCoordinator
from virtbyte_backend.services.extensions.port import ExtensionAgentPort, ExtensionsSupport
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

__all__ = ["ExtensionsService", "VaultOptions"]


@dataclass(frozen=True, slots=True)
class VaultOptions:
    """
    Backup vault credential protection and optional S3 transport override.
    """

    s3_transport: httpx.AsyncBaseTransport | None = None
    encryption_key: str | None = field(default=None, repr=False)


class ExtensionsService:
    """
    Orchestrates QEMU Guest Agent, host device reservations, S3 backup replication, NIC filters, SSH vault & snippets.
    """

    def __init__(
        self,
        session: AsyncSession,
        agents: ExtensionAgentPort | None,
        clock: Clock,
        *,
        vault_options: VaultOptions | None = None,
    ) -> None:
        """
        Build the extensions service over the request session.

        :param session: request-scoped async database session.
        :param agents: optional mTLS agent client.
        :param clock: UTC clock dependency.
        :param vault_options: backup credential protection and S3 transport.
        """
        vault_options = vault_options or VaultOptions()
        repo = ExtensionsRepository(session)
        support = ExtensionsSupport(repo, agents)

        self._guest_agent = GuestAgentCoordinator(repo, support)
        self._guest_devices = GuestAndDevicesCoordinator(repo, support, clock)
        self._backup_vault = BackupAndVaultCoordinator(
            repo, support, s3_transport=vault_options.s3_transport, encryption_key=vault_options.encryption_key
        )
        self._envelope_key = self._backup_vault.envelope_key

    async def inspect_guest(self, project_id: UUID, vm_id: UUID) -> GuestInspectResult:
        """
        Inspect live IP interfaces and filesystems inside a VM via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        return await self._guest_agent.inspect_guest(project_id, vm_id)

    async def freeze_guest(self, project_id: UUID, vm_id: UUID) -> GuestFreezeResult:
        """
        Freeze filesystems inside a running VM via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        return await self._guest_agent.freeze_guest(project_id, vm_id)

    async def thaw_guest(self, project_id: UUID, vm_id: UUID) -> GuestFreezeResult:
        """
        Thaw frozen filesystems inside a running VM via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        return await self._guest_agent.thaw_guest(project_id, vm_id)

    async def trim_guest(self, project_id: UUID, vm_id: UUID, spec: GuestFstrimSpec) -> GuestFstrimResult:
        """
        Discard unused blocks inside mounted guest filesystems via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: optional mountpoint and minimum contiguous free bytes.
        """
        return await self._guest_agent.trim_guest(project_id, vm_id, spec)

    async def sync_guest_time(self, project_id: UUID, vm_id: UUID) -> GuestTimeSyncResult:
        """
        Synchronize a guest's clock to the host UTC clock via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        return await self._guest_agent.sync_guest_time(project_id, vm_id)

    async def set_guest_vcpus(self, project_id: UUID, vm_id: UUID, spec: GuestVcpuToggleSpec) -> GuestVcpuResult:
        """
        Bring guest vCPUs online or offline via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: CPU range expression and target online state.
        """
        return await self._guest_agent.set_guest_vcpus(project_id, vm_id, spec)

    async def inject_guest_ssh_keys(self, project_id: UUID, vm_id: UUID, body: GuestSshInjectRequest) -> None:
        """
        Inject literal and/or vault-stored SSH public keys into a running guest via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param body: target guest user, key references, and append toggle.
        """
        await self._guest_agent.inject_guest_ssh_keys(project_id, vm_id, body)

    async def set_guest_password(self, project_id: UUID, vm_id: UUID, spec: GuestPasswordSpec) -> None:
        """
        Reset a guest OS user password via QEMU Guest Agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param spec: username and new password payload.
        """
        await self._guest_agent.set_guest_password(project_id, vm_id, spec)

    async def list_host_devices(self, node_id: UUID) -> list[HostDeviceView]:
        """
        List catalogued PCI/USB passthrough devices on a host node.

        :param node_id: host node UUID.
        :return: The list of catalogued PCI/USB passthrough devices on a host node.
        """
        return await self._guest_devices.list_host_devices(node_id)

    async def sync_host_devices(self, node_id: UUID, *, capability: str | None = None) -> list[HostDeviceView]:
        """
        Poll the host agent for PCI/USB node devices and upsert DB catalog records.

        :param node_id: host node UUID.
        :param capability: optional capability filter (``pci`` or ``usb_device``).
        """
        return await self._guest_devices.sync_host_devices(node_id, capability=capability)

    async def manage_host_device_driver(
        self, node_id: UUID, device_name: str, spec: HostDeviceActionSpec
    ) -> HostDeviceView:
        """
        Detach from host kernel driver, reattach, or reset a catalogued host device.

        :param node_id: host node UUID.
        :param device_name: libvirt node device name.
        :param spec: driver action specification.
        """
        return await self._guest_devices.manage_host_device_driver(node_id, device_name, spec)

    async def attach_vm_host_device(
        self, project_id: UUID, vm_id: UUID, body: HostDeviceAttachRequest
    ) -> HostDeviceView:
        """
        Reserve a host PCI or USB device for a VM and attach it on the host agent.

        :param project_id: owning project UUID.
        :param vm_id: target VM UUID.
        :param body: device reservation and attachment options.
        """
        return await self._guest_devices.attach_vm_host_device(project_id, vm_id, body)

    async def detach_vm_host_device(
        self, project_id: UUID, vm_id: UUID, body: HostDeviceDetachRequest
    ) -> HostDeviceView:
        """
        Detach a host PCI/USB passthrough device from a VM and release its reservation.

        :param project_id: owning project UUID.
        :param vm_id: target VM UUID.
        :param body: device release options.
        """
        return await self._guest_devices.detach_vm_host_device(project_id, vm_id, body)

    async def list_vm_nics(self, project_id: UUID, vm_id: UUID) -> list[NetworkPortSecurityView]:
        """
        List NIC ports belonging to a VM alongside their bound security groups.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :return: The list of nIC ports belonging to a VM alongside their bound security groups.
        """
        return await self._guest_devices.list_vm_nics(project_id, vm_id)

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
        return await self._guest_devices.bind_nic_security_group(project_id, vm_id, mac, body)

    async def list_backup_targets(self, project_id: UUID) -> list[BackupTargetView]:
        """
        List configured S3 backup targets for a project.

        :param project_id: owning project UUID.
        :return: The list of configured S3 backup targets for a project.
        """
        return await self._backup_vault.list_backup_targets(project_id)

    async def create_backup_target(self, project_id: UUID, body: BackupTargetCreate) -> BackupTargetView:
        """
        Register a new S3 or S3-compatible offsite backup target with envelope-encrypted secret storage.

        :param project_id: owning project UUID.
        :param body: S3 endpoint, bucket, region, and credentials.
        """
        return await self._backup_vault.create_backup_target(project_id, body)

    async def delete_backup_target(self, project_id: UUID, target_id: UUID) -> None:
        """
        Delete an offsite S3 backup target configuration.

        :param project_id: owning project UUID.
        :param target_id: backup target UUID.
        """
        await self._backup_vault.delete_backup_target(project_id, target_id)

    async def replicate_backup_to_s3(
        self,
        project_id: UUID,
        vm_id: UUID,
        backup_id: UUID,
        body: BackupReplicateRequest,
    ) -> BackupReplicationResult:
        """
        Encrypt and replicate a VM backup manifest bundle to an offsite S3 target with AWS SigV4.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param backup_id: READY backup UUID.
        :param body: target selection and optional encryption passphrase.
        """
        return await self._backup_vault.replicate_backup_to_s3(project_id, vm_id, backup_id, body)

    async def list_ssh_keys(self, project_id: UUID) -> list[SshKeyView]:
        """
        List project SSH public keys stored in the vault.

        :param project_id: owning project UUID.
        :return: The list of project SSH public keys stored in the vault.
        """
        return await self._backup_vault.list_ssh_keys(project_id)

    async def create_ssh_key(self, project_id: UUID, body: SshKeyCreate) -> SshKeyView:
        """
        Store a reusable SSH public key with computed SHA-256 fingerprint.

        :param project_id: owning project UUID.
        :param body: SSH key name and OpenSSH public key string.
        """
        return await self._backup_vault.create_ssh_key(project_id, body)

    async def delete_ssh_key(self, project_id: UUID, key_id: UUID) -> None:
        """
        Remove an SSH key from the project vault.

        :param project_id: owning project UUID.
        :param key_id: SSH key UUID.
        """
        await self._backup_vault.delete_ssh_key(project_id, key_id)

    async def list_cloud_init_snippets(self, project_id: UUID) -> list[CloudInitSnippetView]:
        """
        List reusable cloud-init snippets in a project library.

        :param project_id: owning project UUID.
        :return: The list of reusable cloud-init snippets in a project library.
        """
        return await self._backup_vault.list_cloud_init_snippets(project_id)

    async def create_cloud_init_snippet(self, project_id: UUID, body: CloudInitSnippetCreate) -> CloudInitSnippetView:
        """
        Save a reusable cloud-init snippet template in the project library.

        :param project_id: owning project UUID.
        :param body: snippet metadata, packages, and YAML user-data.
        """
        return await self._backup_vault.create_cloud_init_snippet(project_id, body)

    async def delete_cloud_init_snippet(self, project_id: UUID, snippet_id: UUID) -> None:
        """
        Delete a cloud-init snippet template from the project library.

        :param project_id: owning project UUID.
        :param snippet_id: snippet UUID.
        """
        await self._backup_vault.delete_cloud_init_snippet(project_id, snippet_id)

    def _decrypt_target_secret(self, ciphertext: bytes) -> bytes:
        """
        Decrypt a stored S3 secret using the active envelope key, falling back to legacy key material.

        :param ciphertext: base64-decoded encrypted credential payload.
        """
        return self._backup_vault.decrypt_target_secret(ciphertext)
