"""
Settlement rules for VM lifecycle, provisioning, configuration, deletion, cleanup, and cloning.
"""

from virtbyte_backend.models import ManagedVm, OperationTask, RetentionReceipt
from virtbyte_backend.repositories.storage import ACTIVE_ATTACHMENT_STATES
from virtbyte_backend.repositories.storage.records import AttachmentTransition
from virtbyte_backend.services.settlement.context import MIB, SettlementOutcome, SettlementRepos
from virtbyte_contracts.commands import ConfigureSpec, DeletePolicy, DeleteSpec

__all__ = ["bound", "cleaned", "configured", "deleted", "provisioned", "vm_cloned"]


async def bound(
    _repos: SettlementRepos,
    vm: ManagedVm,
    _task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Mark a claimed VM as bound to its guest.

    :param _repos: transaction repositories.
    :param vm: the VM.
    :param _task: the finished claim.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    vm.adopted = vm.adopted or outcome.succeeded


async def provisioned(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Bind a provisioned VM and settle its owned and attached disks.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished provisioning.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    await bound(repos, vm, task, outcome)
    await repos.set_disks(vm, None, "READY" if outcome.succeeded else "RECOVERY_REQUIRED")
    await repos.storage.settle_vm_attachments(
        vm.id,
        AttachmentTransition(
            to_state="ATTACHED" if outcome.succeeded else "RECOVERY_REQUIRED", only_states=("RESERVED",)
        ),
    )


async def configured(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Apply a confirmed configuration or release unconfirmed disk reservations on failure.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished configure task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    target = ConfigureSpec.model_validate(task.command["configure"])
    if target.iso_only:
        if outcome.succeeded:
            vm.iso_image_id = target.iso.iso_id if target.iso is not None else None

        return

    if not outcome.succeeded:
        await repos.storage.settle_vm_attachments(
            vm.id, AttachmentTransition(to_state="DETACHED", only_states=("RESERVED",))
        )
        return

    vm.vcpus = target.vcpus
    vm.memory_bytes = target.memory_mib * MIB
    vm.hardware = target.hardware.model_dump(mode="json")
    vm.iso_image_id = target.iso.iso_id if target.iso is not None else None

    kept_ids = {disk.disk_id for disk in target.attached_disks}
    if kept_ids:
        await repos.storage.settle_vm_attachments(
            vm.id, AttachmentTransition(to_state="ATTACHED", only_states=("RESERVED",), only_disk_ids=kept_ids)
        )

    await repos.storage.settle_vm_attachments(
        vm.id,
        AttachmentTransition(
            to_state="DETACHED", only_states=ACTIVE_ATTACHMENT_STATES, exclude_disk_ids=kept_ids or None
        ),
    )
    await repos.storage.trim_extra_ports(vm.id, len(target.extra_nics))


async def deleted(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Tombstone a deleted VM, record retention receipts or release owned disks, and detach attached disks.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: the finished delete task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    vm.deleted_at = outcome.now
    await repos.vms.delete_snapshots_of(vm.id)

    policy = DeleteSpec.model_validate(task.command["delete"]).policy
    if policy is DeletePolicy.DELETE_OWNED:
        await repos.set_disks(vm, None, "RELEASED")
    else:
        await _retain_owned_disks(repos, vm, task)

    await repos.storage.settle_vm_attachments(
        vm.id, AttachmentTransition(to_state="DETACHED", only_states=ACTIVE_ATTACHMENT_STATES)
    )


async def cleaned(
    repos: SettlementRepos,
    vm: ManagedVm,
    _task: OperationTask,
    _outcome: SettlementOutcome,
) -> None:
    """
    Release the retained disks a cleanup removed.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param _task: the finished cleanup task.
    :param _outcome: terminal command status, timestamp and agent reply.
    """
    await repos.set_disks(vm, "RETAINED", "RELEASED")


async def vm_cloned(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Bind a cloned target VM and mark its disks ``READY``, or mark them ``RECOVERY_REQUIRED``.

    :param repos: transaction repositories.
    :param vm: the cloned target VM.
    :param task: finished ``VM_CLONE`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    await bound(repos, vm, task, outcome)
    await repos.set_disks(vm, None, "READY" if outcome.succeeded else "RECOVERY_REQUIRED")


async def _retain_owned_disks(repos: SettlementRepos, vm: ManagedVm, task: OperationTask) -> None:
    """
    Mark the deleted VM's owned disks retained and create their receipts.

    :param repos: transaction repositories.
    :param vm: deleted VM.
    :param task: completed deletion task.
    """
    disks = await repos.vms.disks(vm.id)
    receipts: list[RetentionReceipt] = []
    for disk in disks:
        disk.state = "RETAINED"
        receipts.append(
            RetentionReceipt(
                project_id=vm.project_id,
                vm_id=vm.id,
                task_id=task.id,
                disk_id=disk.id,
                capacity_bytes=disk.capacity_bytes,
                role=disk.role,
                slot=disk.slot,
            )
        )

    repos.storage.add_retention_receipts(receipts)
