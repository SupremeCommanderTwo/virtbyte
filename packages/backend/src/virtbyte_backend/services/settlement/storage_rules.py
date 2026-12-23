"""
Settlement rules for snapshots, backups, disk moves, disk resize, and OVA exports.
"""

from uuid import UUID

from virtbyte_backend.domain.backups import select_prunable_backups
from virtbyte_backend.models import ManagedVm, OperationTask
from virtbyte_backend.services.settlement.context import MIB, SettlementOutcome, SettlementRepos
from virtbyte_contracts.commands import DiskMoveSpec, DiskResizeSpec

__all__ = [
    "backup_created",
    "backup_deleted",
    "backup_restored",
    "disk_moved",
    "disk_resized",
    "ova_exported",
    "reverted",
    "snapshot_created",
    "snapshot_deleted",
]


async def snapshot_created(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Mark a snapshot READY, or keep it as FAILED with the task's error.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished creation.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    snapshot = await repos.snapshots.get(_snapshot_id(task))
    if snapshot is None:
        return

    snapshot.state = "READY" if outcome.succeeded else "FAILED"
    snapshot.error = None if outcome.succeeded else task.last_error
    if outcome.succeeded:
        await repos.snapshots.set_current(vm.id, snapshot.id)


async def snapshot_deleted(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Forget a deleted snapshot, or return it to READY with the task's error.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished deletion.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    snapshot = await repos.snapshots.get(_snapshot_id(task))
    if snapshot is None:
        return

    if outcome.succeeded:
        await repos.snapshots.reparent_children(vm.id, snapshot.id, snapshot.parent_id)
        if snapshot.is_current:
            await repos.snapshots.set_current(vm.id, snapshot.parent_id)

        await repos.snapshots.delete(snapshot)
        return

    snapshot.state, snapshot.error = "READY", task.last_error


async def reverted(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Give a reverted VM back the size and hardware the snapshot recorded.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished revert.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    snapshot = await repos.snapshots.get(_snapshot_id(task))
    if snapshot is None or not outcome.succeeded:
        return

    vm.vcpus = int(snapshot.config["vcpus"])
    vm.memory_bytes = int(snapshot.config["memory_mib"]) * MIB
    vm.hardware = snapshot.config["hardware"]
    await repos.snapshots.set_current(vm.id, snapshot.id)


async def backup_created(
    repos: SettlementRepos,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Mark a finished backup ``READY`` with its verified size and checksums, or ``FAILED``.

    :param repos: transaction repositories.
    :param task: finished backup creation task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    backup = await repos.backups.get(_backup_id(task))
    if backup is None:
        return

    if not outcome.succeeded:
        backup.state = "FAILED"
        backup.error = task.last_error
        return

    backup.state = "READY"
    backup.error = None
    backup.completed_at = outcome.now
    if outcome.response is not None:
        backup.size_bytes = outcome.response.backup_bytes
        backup.checksums = outcome.response.backup_checksums or {}

    if backup.schedule_id is None:
        return

    schedule = await repos.backups.get_schedule_by_id(backup.schedule_id)
    if schedule is None:
        return

    existing = await repos.backups.of_schedule(schedule.id)
    for old in select_prunable_backups(existing, retention_count=schedule.retention_count):
        await repos.backups.delete(old)


async def backup_restored(
    repos: SettlementRepos,
    _vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Return a backup from ``RESTORING`` to ``READY`` once disks finish uploading.

    :param repos: transaction repositories.
    :param _vm: the VM.
    :param task: finished restore task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    backup = await repos.backups.get(_backup_id(task))
    if backup is None:
        return

    backup.state = "READY"
    backup.error = None if outcome.succeeded else task.last_error


async def backup_deleted(
    repos: SettlementRepos,
    _vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Delete a backup record after archive removal, or return it to ``READY`` on failure.

    :param repos: transaction repositories.
    :param _vm: the VM.
    :param task: finished backup deletion task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    backup = await repos.backups.get(_backup_id(task))
    if backup is None:
        return

    if outcome.succeeded:
        await repos.backups.delete(backup)
        return

    backup.state = "READY"
    backup.error = task.last_error


async def disk_moved(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Update the moved virtual disk's ``pool_id`` to the destination pool once confirmed.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: finished disk move task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    if not outcome.succeeded:
        return

    spec = DiskMoveSpec.model_validate(task.command["disk_move"])
    target_pool = await repos.ops.get_pool_by_node_uuid(vm.node_id, spec.target_pool_uuid)
    disk = await repos.ops.get_disk_by_id(spec.disk_id)
    if target_pool is not None and disk is not None:
        disk.pool_id = target_pool.id


async def ova_exported(
    repos: SettlementRepos,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Mark a finished OVA export archive ``READY`` with size and checksum, or ``FAILED``.

    :param repos: transaction repositories.
    :param task: finished OVA export task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    export = await repos.ops.get_ova_export_by_id(UUID(task.command["ova_export"]["export_id"]))
    if export is None:
        return

    if not outcome.succeeded:
        export.state = "FAILED"
        export.error = task.last_error
        return

    export.state = "READY"
    export.error = None
    export.completed_at = outcome.now
    if outcome.response is not None:
        export.size_bytes = outcome.response.ova_bytes
        export.sha256 = outcome.response.ova_sha256


async def disk_resized(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Record increased capacity on the resized owned VM disk.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: finished ``DISK_RESIZE`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    if not outcome.succeeded:
        return

    spec = DiskResizeSpec.model_validate(task.command["disk_resize"])
    for disk in await repos.vms.disks(vm.id):
        if disk.volume_name == spec.volume_name:
            disk.capacity_bytes = spec.new_capacity_bytes


def _snapshot_id(task: OperationTask) -> UUID:
    """
    Return the snapshot UUID carried by a snapshot task.

    :param task: the snapshot task.
    :return: The snapshot UUID carried by a snapshot task.
    """
    return UUID(task.command["snapshot"]["snapshot_id"])


def _backup_id(task: OperationTask) -> UUID:
    """
    Return the backup UUID carried inside a backup task command payload.

    :param task: backup operation task.
    :return: The backup UUID carried inside a backup task command payload.
    """
    return UUID(task.command["backup"]["backup_id"])
