"""
Persistence queries for host devices, offsite S3 backup targets, NIC security bindings, SSH keys, and snippets.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    BackupTarget,
    CloudInitSnippet,
    HostDeviceReservation,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    Project,
    SecurityGroup,
    SshKeyVault,
    VmBackup,
)

__all__ = ["ExtensionsRepository"]


class ExtensionsRepository:
    """
    Database queries for extensions covering passthrough devices, S3 targets, SSH keys, and cloud-init snippets.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository over the active database session.

        :param session: request-scoped async session.
        """
        self._session = session

    async def get_node(self, node_id: UUID) -> Node | None:
        """
        Return a node by primary key.

        :param node_id: node UUID.
        :return: A node by primary key.
        """
        return await self._session.get(Node, node_id)

    async def get_project(self, project_id: UUID) -> Project | None:
        """
        Return a project by primary key.

        :param project_id: project UUID.
        :return: A project by primary key.
        """
        return await self._session.get(Project, project_id)

    async def get_vm(self, project_id: UUID, vm_id: UUID) -> ManagedVm | None:
        """
        Return a managed VM belonging to ``project_id``.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :return: A managed VM belonging to ``project_id``.
        """
        statement = select(ManagedVm).where(ManagedVm.project_id == project_id, ManagedVm.id == vm_id)
        return await self._session.scalar(statement)

    async def list_host_devices(self, node_id: UUID) -> list[HostDeviceReservation]:
        """
        List known PCI/USB host devices on a node, ordered by device name.

        :param node_id: host node UUID.
        :return: The list of known PCI/USB host devices on a node, ordered by device name.
        """
        statement = (
            select(HostDeviceReservation)
            .where(HostDeviceReservation.node_id == node_id)
            .order_by(HostDeviceReservation.device_name)
        )
        return list((await self._session.scalars(statement)).all())

    async def find_host_device(self, node_id: UUID, device_name: str) -> HostDeviceReservation | None:
        """
        Return one node device record by ``(node_id, device_name)``.

        :param node_id: host node UUID.
        :param device_name: libvirt node device name.
        :return: One node device record by ``(node_id, device_name)``.
        """
        statement = select(HostDeviceReservation).where(
            HostDeviceReservation.node_id == node_id,
            HostDeviceReservation.device_name == device_name,
        )
        return await self._session.scalar(statement)

    async def find_host_device_by_id(self, device_id: UUID) -> HostDeviceReservation | None:
        """
        Return a host device record by primary key.

        :param device_id: host device row UUID.
        :return: A host device record by primary key.
        """
        return await self._session.get(HostDeviceReservation, device_id)

    async def add_host_device(self, device: HostDeviceReservation) -> None:
        """
        Persist a newly discovered host device row.

        :param device: host device ORM row.
        """
        self._session.add(device)
        await self._session.flush()

    async def list_vm_ports(self, project_id: UUID, vm_id: UUID) -> list[NetworkPort]:
        """
        List NIC ports belonging to a managed VM ordered by slot.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :return: The list of nIC ports belonging to a managed VM ordered by slot.
        """
        statement = (
            select(NetworkPort)
            .where(NetworkPort.project_id == project_id, NetworkPort.vm_id == vm_id)
            .order_by(NetworkPort.slot)
        )
        return list((await self._session.scalars(statement)).all())

    async def find_vm_port(self, project_id: UUID, vm_id: UUID, mac: str) -> NetworkPort | None:
        """
        Look up a VM NIC port by MAC address.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param mac: NIC MAC address.
        """
        statement = select(NetworkPort).where(
            NetworkPort.project_id == project_id,
            NetworkPort.vm_id == vm_id,
            NetworkPort.mac == mac,
        )
        return await self._session.scalar(statement)

    async def get_network(self, network_id: UUID) -> Network | None:
        """
        Return a host libvirt network row by UUID.

        :param network_id: network UUID.
        :return: A host libvirt network row by UUID.
        """
        return await self._session.get(Network, network_id)

    async def find_security_group_by_name(self, project_id: UUID, name: str) -> SecurityGroup | None:
        """
        Look up a project security group by its name or libvirt filter name.

        :param project_id: owning project UUID.
        :param name: security group display name.
        """
        statement = select(SecurityGroup).where(SecurityGroup.project_id == project_id, SecurityGroup.name == name)
        return await self._session.scalar(statement)

    async def list_backup_targets(self, project_id: UUID) -> list[BackupTarget]:
        """
        List offsite S3 backup targets for a project.

        :param project_id: owning project UUID.
        :return: The list of offsite S3 backup targets for a project.
        """
        statement = (
            select(BackupTarget)
            .where(BackupTarget.project_id == project_id)
            .order_by(BackupTarget.created_at.desc(), BackupTarget.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def get_backup_target(self, project_id: UUID, target_id: UUID) -> BackupTarget | None:
        """
        Return an offsite S3 backup target scoped to ``project_id``.

        :param project_id: owning project UUID.
        :param target_id: backup target UUID.
        :return: An offsite S3 backup target scoped to ``project_id``.
        """
        statement = select(BackupTarget).where(BackupTarget.project_id == project_id, BackupTarget.id == target_id)
        return await self._session.scalar(statement)

    async def find_backup_target_by_name(self, project_id: UUID, name: str) -> BackupTarget | None:
        """
        Find a backup target by project and unique name.

        :param project_id: owning project UUID.
        :param name: target label.
        :return: A backup target by project and unique name.
        """
        statement = select(BackupTarget).where(BackupTarget.project_id == project_id, BackupTarget.name == name)
        return await self._session.scalar(statement)

    async def add_backup_target(self, target: BackupTarget) -> None:
        """
        Persist a new offsite S3 backup target row.

        :param target: backup target ORM row.
        """
        self._session.add(target)
        await self._session.flush()

    async def delete_backup_target(self, target: BackupTarget) -> None:
        """
        Delete an offsite S3 backup target row.

        :param target: backup target ORM row.
        """
        await self._session.delete(target)

    async def get_vm_backup(self, project_id: UUID, vm_id: UUID, backup_id: UUID) -> VmBackup | None:
        """
        Return a VM backup record scoped to ``(project_id, vm_id)``.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :param backup_id: backup UUID.
        :return: A VM backup record scoped to ``(project_id, vm_id)``.
        """
        statement = select(VmBackup).where(
            VmBackup.project_id == project_id,
            VmBackup.vm_id == vm_id,
            VmBackup.id == backup_id,
        )
        return await self._session.scalar(statement)

    async def list_ssh_keys(self, project_id: UUID) -> list[SshKeyVault]:
        """
        List project SSH public keys ordered newest first.

        :param project_id: owning project UUID.
        :return: The list of project SSH public keys ordered newest first.
        """
        statement = (
            select(SshKeyVault)
            .where(SshKeyVault.project_id == project_id)
            .order_by(SshKeyVault.created_at.desc(), SshKeyVault.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def get_ssh_keys_by_ids(self, project_id: UUID, key_ids: list[UUID]) -> list[SshKeyVault]:
        """
        Fetch vault SSH keys matching ``key_ids`` in a single project.

        :param project_id: owning project UUID.
        :param key_ids: requested vault key UUIDs.
        :return: Vault SSH keys matching ``key_ids`` in a single project.
        """
        if not key_ids:
            return []

        statement = select(SshKeyVault).where(SshKeyVault.project_id == project_id, SshKeyVault.id.in_(key_ids))
        return list((await self._session.scalars(statement)).all())

    async def find_ssh_key_by_name(self, project_id: UUID, name: str) -> SshKeyVault | None:
        """
        Find a vault SSH key by project and unique name.

        :param project_id: owning project UUID.
        :param name: SSH key name.
        :return: A vault SSH key by project and unique name.
        """
        statement = select(SshKeyVault).where(SshKeyVault.project_id == project_id, SshKeyVault.name == name)
        return await self._session.scalar(statement)

    async def get_ssh_key(self, project_id: UUID, key_id: UUID) -> SshKeyVault | None:
        """
        Return one vault SSH key by UUID scoped to ``project_id``.

        :param project_id: owning project UUID.
        :param key_id: SSH key UUID.
        :return: One vault SSH key by UUID scoped to ``project_id``.
        """
        statement = select(SshKeyVault).where(SshKeyVault.project_id == project_id, SshKeyVault.id == key_id)
        return await self._session.scalar(statement)

    async def add_ssh_key(self, entry: SshKeyVault) -> None:
        """
        Persist a vault SSH public key entry.

        :param entry: SSH key ORM row.
        """
        self._session.add(entry)
        await self._session.flush()

    async def delete_ssh_key(self, entry: SshKeyVault) -> None:
        """
        Delete a vault SSH public key entry.

        :param entry: SSH key ORM row.
        """
        await self._session.delete(entry)

    async def list_cloud_init_snippets(self, project_id: UUID) -> list[CloudInitSnippet]:
        """
        List reusable cloud-init snippets in a project.

        :param project_id: owning project UUID.
        :return: The list of reusable cloud-init snippets in a project.
        """
        statement = (
            select(CloudInitSnippet)
            .where(CloudInitSnippet.project_id == project_id)
            .order_by(CloudInitSnippet.created_at.desc(), CloudInitSnippet.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def find_cloud_init_snippet_by_name(self, project_id: UUID, name: str) -> CloudInitSnippet | None:
        """
        Find a cloud-init snippet by project and unique name.

        :param project_id: owning project UUID.
        :param name: snippet label.
        :return: A cloud-init snippet by project and unique name.
        """
        statement = select(CloudInitSnippet).where(
            CloudInitSnippet.project_id == project_id, CloudInitSnippet.name == name
        )
        return await self._session.scalar(statement)

    async def get_cloud_init_snippet(self, project_id: UUID, snippet_id: UUID) -> CloudInitSnippet | None:
        """
        Return a cloud-init snippet scoped to ``project_id``.

        :param project_id: owning project UUID.
        :param snippet_id: snippet UUID.
        :return: A cloud-init snippet scoped to ``project_id``.
        """
        statement = select(CloudInitSnippet).where(
            CloudInitSnippet.project_id == project_id, CloudInitSnippet.id == snippet_id
        )
        return await self._session.scalar(statement)

    async def add_cloud_init_snippet(self, snippet: CloudInitSnippet) -> None:
        """
        Persist a new cloud-init snippet.

        :param snippet: cloud-init snippet ORM row.
        """
        self._session.add(snippet)
        await self._session.flush()

    async def delete_cloud_init_snippet(self, snippet: CloudInitSnippet) -> None:
        """
        Delete a cloud-init snippet.

        :param snippet: cloud-init snippet ORM row.
        """
        await self._session.delete(snippet)
