"""
Disk record projections, state constants, and batch hydration queries.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    DiskAttachment,
    ManagedVm,
    Network,
    RetainedDiskFence,
    RetentionReceipt,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.models.projections import DiskRecord

__all__ = [
    "ACTIVE_ATTACHMENT_STATES",
    "ATTACHABLE_ROLES",
    "BLOCKING_CLEANUP_STATUSES",
    "AttachmentTransition",
    "DiskRecord",
    "active_attachments_for_disks",
    "disk_visibility_filter",
    "existing_fences",
    "hydrate_disk_records",
    "list_all_networks",
    "list_all_pools",
    "reserved_bytes_by_pool",
]

ATTACHABLE_ROLES: Final[tuple[str, ...]] = ("root", "data")
ACTIVE_ATTACHMENT_STATES: Final[tuple[str, ...]] = ("RESERVED", "ATTACHED", "RECOVERY_REQUIRED")
BLOCKING_CLEANUP_STATUSES: Final[tuple[str, ...]] = ("PENDING", "RUNNING", "WAITING", "SUCCEEDED")


def disk_visibility_filter(
    visible_to_user_id: UUID | None,
    shared_disk_ids: set[UUID] | None,
    shared_vm_ids: set[UUID] | None,
) -> ColumnElement[bool] | None:
    """
    Build a SQLAlchemy filter restricting disk queries to owned or ACL-shared disks and VMs.

    :param visible_to_user_id: user UUID when ``scope == 'own'``, or ``None`` for unrestricted.
    :param shared_disk_ids: explicit ACL-shared disk UUIDs.
    :param shared_vm_ids: explicit ACL-shared VM UUIDs whose disks become visible.
    :return: A SQLAlchemy filter restricting disk queries to owned or ACL-shared disks and VMs.
    """
    if visible_to_user_id is None:
        return None

    predicates: list[ColumnElement[bool]] = [
        VirtualDisk.owner_user_id == visible_to_user_id,
        ManagedVm.owner_user_id == visible_to_user_id,
    ]
    if shared_disk_ids:
        predicates.append(VirtualDisk.id.in_(shared_disk_ids))

    if shared_vm_ids:
        predicates.append(VirtualDisk.vm_id.in_(shared_vm_ids))

    return or_(*predicates)


@dataclass(frozen=True, slots=True)
class AttachmentTransition:
    """
    Target attachment state and matching current states or disk ID subsets.
    """

    to_state: str
    only_states: tuple[str, ...] = ACTIVE_ATTACHMENT_STATES
    only_disk_ids: set[UUID] | None = None
    exclude_disk_ids: set[UUID] | None = None


async def existing_fences(session: AsyncSession, source_vm_ids: list[UUID]) -> set[UUID]:
    """
    Return which source VM ids already have a cleanup fence.

    :param session: database session.
    :param source_vm_ids: source VM ids to check.
    :return: Which source VM ids already have a cleanup fence.
    """
    if not source_vm_ids:
        return set()

    statement = select(RetainedDiskFence.source_vm_id).where(RetainedDiskFence.source_vm_id.in_(source_vm_ids))
    return set((await session.scalars(statement)).all())


async def active_attachments_for_disks(session: AsyncSession, disk_ids: list[UUID]) -> list[DiskAttachment]:
    """
    Return any active attachment records holding any of ``disk_ids``.

    :param session: database session.
    :param disk_ids: disk identities.
    :return: Any active attachment records holding any of ``disk_ids``.
    """
    if not disk_ids:
        return []

    statement = select(DiskAttachment).where(
        DiskAttachment.disk_id.in_(disk_ids),
        DiskAttachment.state.in_(ACTIVE_ATTACHMENT_STATES),
    )
    return list((await session.scalars(statement)).all())


async def hydrate_disk_records(session: AsyncSession, rows: list[tuple[VirtualDisk, ManagedVm]]) -> list[DiskRecord]:
    """
    Attach active attachments, cleanup-fence status and retention receipt proof to disks.

    :param session: database session.
    :param rows: pairs of ``(VirtualDisk, ManagedVm)``.
    """
    if not rows:
        return []

    disk_ids = [disk.id for disk, _ in rows]
    origin_ids = list({disk.origin_vm_id for disk, _ in rows})

    active_rows = await active_attachments_for_disks(session, disk_ids)
    active_by_disk = {att.disk_id: att for att in active_rows}

    retired_sources = await existing_fences(session, origin_ids)
    receipts_stmt = select(RetentionReceipt.disk_id).where(RetentionReceipt.disk_id.in_(disk_ids))
    verified_disks = set((await session.scalars(receipts_stmt)).all())

    return [
        DiskRecord(
            disk=disk,
            vm=vm,
            active_attachment=active_by_disk.get(disk.id),
            cleanup_retired=disk.origin_vm_id in retired_sources,
            retention_verified=disk.id in verified_disks,
        )
        for disk, vm in rows
    ]


async def list_all_pools(session: AsyncSession) -> list[StoragePool]:
    """
    Return every storage pool ordered by id.

    :param session: database session.
    :return: Every storage pool ordered by id.
    """
    statement = select(StoragePool).order_by(StoragePool.id)
    return list((await session.scalars(statement)).all())


async def list_all_networks(session: AsyncSession) -> list[Network]:
    """
    Return every virtual network ordered by id.

    :param session: database session.
    :return: Every virtual network ordered by id.
    """
    statement = select(Network).order_by(Network.id)
    return list((await session.scalars(statement)).all())


async def reserved_bytes_by_pool(session: AsyncSession) -> dict[UUID, int]:
    """
    Map each storage pool UUID to capacity held by its non-released disks.

    :param session: database session.
    """
    statement = (
        select(VirtualDisk.pool_id, func.coalesce(func.sum(VirtualDisk.capacity_bytes), 0))
        .where(VirtualDisk.state != "RELEASED")
        .group_by(VirtualDisk.pool_id)
    )
    rows = (await session.execute(statement)).all()
    return {pool_id: int(total or 0) for pool_id, total in rows}
