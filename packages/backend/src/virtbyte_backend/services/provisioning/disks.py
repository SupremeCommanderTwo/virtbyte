"""
Virtual disk queries, retained-disk locking/fencing, and MAC allocation for provisioning.
"""

import secrets
from typing import Final
from uuid import UUID

from virtbyte_backend.domain.list_queries import MAX_PAGE_SIZE, AttachableDiskQuery, DiskQuery
from virtbyte_backend.errors import DiskNotFoundError, PlacementRefusedError
from virtbyte_backend.models import DiskAttachment, RetainedDiskFence, VirtualDisk
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.storage import ATTACHABLE_ROLES, DiskRecord, StorageRepository
from virtbyte_backend.schemas.provisioning import DiskPage, DiskView

__all__ = ["MAC_ATTEMPTS", "ProvisioningDisks", "reserve_attachment"]

MAC_ATTEMPTS: Final[int] = 8


class ProvisioningDisks:
    """
    Handles virtual disk views, retained-disk attach validation, cleanup fences, and MAC allocation.
    """

    def __init__(self, storage: StorageRepository, ownership: OwnershipRepository | None = None) -> None:
        """
        Initialise the disk helper with the storage repository.

        :param storage: storage pool, disk, attachment, and port repository.
        :param ownership: optional ownership lookup repository for user labels.
        """
        self._storage = storage
        self._ownership = ownership

    async def list_disks(
        self,
        project_id: UUID,
        query: DiskQuery,
    ) -> DiskPage:
        """
        Return a page of a project's virtual disks, ordered by id.

        Retained disks of deleted VMs stay listed with their tombstone.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's virtual disks, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        page = await self._storage.disk_page(project_id, query.lookahead())
        names = await self._owner_names(page)
        return DiskPage.from_items([_disk_view(record, names) for record in page], query.limit)

    async def list_attachable_disks(
        self,
        project_id: UUID,
        query: AttachableDiskQuery,
    ) -> DiskPage:
        """
        Return retained platform disks eligible to be reattached to another VM.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: Retained platform disks eligible to be reattached to another VM.
        """
        query = query.capped(MAX_PAGE_SIZE)
        page = await self._storage.attachable_disks_page(project_id, query.lookahead())
        names = await self._owner_names(page)
        return DiskPage.from_items([_disk_view(record, names) for record in page], query.limit)

    async def get_disk(self, project_id: UUID, disk_id: UUID) -> DiskView:
        """
        Return one disk's full metadata, active attachment and retention fence/receipt status.

        :param project_id: the project.
        :param disk_id: the disk.
        :raises DiskNotFoundError: if no such disk exists in the project.
        :return: One disk's full metadata, active attachment and retention fence/receipt status.
        """
        record = await self._storage.disk_by_id(project_id, disk_id)
        if record is None:
            raise DiskNotFoundError(str(disk_id))

        names = await self._owner_names([record])
        return _disk_view(record, names)

    async def lock_and_validate_attachable_disks(
        self,
        project_id: UUID,
        disk_ids: list[UUID],
        *,
        required_pool_id: UUID | None = None,
    ) -> list[VirtualDisk]:
        """
        Lock retained disks and their deleted origin VMs, verifying attachability.

        :param project_id: project owning both the disks and the target VM.
        :param disk_ids: ordered retained disk identities to attach.
        :param required_pool_id: optional pool identity the disks must reside on.
        :raises PlacementRefusedError: if any disk is missing, not retained, active elsewhere or cleanup-blocked.
        """
        if not disk_ids:
            return []

        disks = await self._storage.lock_disks(project_id, disk_ids)
        by_id = {disk.id: disk for disk in disks}
        if len(by_id) != len(set(disk_ids)):
            raise PlacementRefusedError("one or more requested attached disks do not exist in this project")

        ordered = [by_id[disk_id] for disk_id in disk_ids]
        pools = {disk.pool_id for disk in ordered}
        wrong_pool = len(pools) > 1 or (required_pool_id is not None and required_pool_id not in pools)
        if wrong_pool:
            raise PlacementRefusedError("all attached disks must reside in the VM's storage pool")

        source_ids = sorted({disk.origin_vm_id for disk in ordered}, key=str)
        source_vms = {vm.id: vm for vm in await self._storage.lock_source_vms(project_id, source_ids)}

        for disk in ordered:
            if disk.state != "RETAINED" or disk.role not in ATTACHABLE_ROLES:
                raise PlacementRefusedError(f"disk {disk.volume_name} is not an attachable RETAINED disk")

            source = source_vms.get(disk.origin_vm_id)
            if source is None or source.deleted_at is None:
                raise PlacementRefusedError(f"origin VM of disk {disk.volume_name} is not deleted")

            if await self._storage.active_cleanup_exists(disk.origin_vm_id):
                raise PlacementRefusedError(f"cleanup has already started for origin VM of disk {disk.volume_name}")

        active = await self._storage.active_attachments_for_disks([disk.id for disk in ordered])
        if active:
            raise PlacementRefusedError("one or more requested retained disks are already attached to a VM")

        return ordered

    async def create_fences(self, project_id: UUID, target_vm_id: UUID, disks: list[VirtualDisk]) -> None:
        """
        Insert permanent source-VM cleanup fences for any origin VM not yet fenced.

        :param project_id: the project.
        :param target_vm_id: target VM reusing the retained disks.
        :param disks: newly attached retained disks.
        """
        existing = await self._storage.existing_fences(list({disk.origin_vm_id for disk in disks}))
        new_fences: list[RetainedDiskFence] = []
        seen: set[UUID] = set()
        for disk in disks:
            if disk.origin_vm_id in existing or disk.origin_vm_id in seen:
                continue

            seen.add(disk.origin_vm_id)
            new_fences.append(
                RetainedDiskFence(
                    source_vm_id=disk.origin_vm_id,
                    project_id=project_id,
                    fenced_by_vm_id=target_vm_id,
                    disk_id=disk.id,
                )
            )

        if new_fences:
            self._storage.add_fences(new_fences)

    async def free_mac(self) -> str:
        """
        Return a locally administered MAC address that no port uses.

        :raises PlacementRefusedError: in the astronomically unlikely case of no luck.
        :return: A locally administered MAC address that no port uses.
        """
        for _ in range(MAC_ATTEMPTS):
            mac = f"52:54:00:{secrets.token_bytes(3).hex(':')}"
            if not await self._storage.mac_taken(mac):
                return mac

        raise PlacementRefusedError("could not allocate a MAC address")

    async def _owner_names(self, records: list[DiskRecord]) -> dict[UUID, str]:
        """
        Resolve owner user UUIDs on ``records`` into display names.

        :param records: fetched disk records.
        :return: Owner user UUIDs on ``records`` into display names.
        """
        if self._ownership is None:
            return {}

        user_ids = [
            rec.disk.owner_user_id if rec.disk.owner_user_id is not None else rec.vm.owner_user_id for rec in records
        ]
        return await self._ownership.owner_display_names(user_ids)


def reserve_attachment(disk: VirtualDisk, project_id: UUID, vm_id: UUID, slot: int) -> DiskAttachment:
    """
    Advance a locked retained disk's epoch and create its reservation on the validated pool.

    :param disk: locked retained disk.
    :param project_id: owning project.
    :param vm_id: attaching VM.
    :param slot: requested disk slot.
    """
    disk.attachment_epoch += 1
    return DiskAttachment(
        project_id=project_id,
        disk_id=disk.id,
        vm_id=vm_id,
        epoch=disk.attachment_epoch,
        slot=slot,
        pool_id=disk.pool_id,
        state="RESERVED",
    )


def _disk_view(record: DiskRecord, owner_names: dict[UUID, str] | None = None) -> DiskView:
    """
    Build a ``DiskView`` from a repository disk record.

    :param record: virtual disk record with attachment and fence flags.
    :param owner_names: optional resolved owner display names keyed by user UUID.
    :return: A ``DiskView`` from a repository disk record.
    """
    owner_id = record.disk.owner_user_id if record.disk.owner_user_id is not None else record.vm.owner_user_id
    owner_display_name = owner_names.get(owner_id) if owner_names and owner_id is not None else None
    return DiskView.of(
        record,
        owner_display_name=owner_display_name,
    )
