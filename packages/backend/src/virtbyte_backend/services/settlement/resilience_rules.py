"""
Settlement rules for online hot-plug operations, live migration, and Fault Tolerance.
"""

from uuid import UUID

from virtbyte_backend.models import ManagedVm, OperationTask
from virtbyte_backend.repositories.storage import ACTIVE_ATTACHMENT_STATES
from virtbyte_backend.repositories.storage.records import AttachmentTransition
from virtbyte_backend.services.settlement.context import MIB, SettlementOutcome, SettlementRepos
from virtbyte_contracts.commands import (
    FtConfigureSpec,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    LiveMigrateSpec,
)

__all__ = ["ft_configured", "hot_plugged_cpu_mem", "hot_plugged_device", "live_migrated"]


async def hot_plugged_cpu_mem(
    _repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Update VM vCPUs and memory reservation after an online CPU/memory resize succeeds.

    :param _repos: transaction repositories.
    :param vm: the VM.
    :param task: finished ``HOT_PLUG_CPU_MEM`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    if not outcome.succeeded:
        return

    spec = HotPlugCpuMemSpec.model_validate(task.command["hot_plug_cpu_mem"])
    if spec.vcpus is not None:
        vm.vcpus = spec.vcpus

    if spec.memory_mib is not None:
        vm.memory_bytes = spec.memory_mib * MIB


async def hot_plugged_device(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Settle newly attached or detached data disks/extra NICs after ``HOT_PLUG_DEVICE``.

    :param repos: transaction repositories.
    :param vm: the VM.
    :param task: finished ``HOT_PLUG_DEVICE`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    spec = HotPlugDeviceSpec.model_validate(task.command["hot_plug_device"])
    if not outcome.succeeded:
        await repos.storage.settle_vm_attachments(
            vm.id, AttachmentTransition(to_state="DETACHED", only_states=("RESERVED",))
        )
        return

    if spec.action == "attach_disk" and spec.volume_name is not None:
        await repos.storage.settle_vm_attachments(
            vm.id, AttachmentTransition(to_state="ATTACHED", only_states=("RESERVED",))
        )
        return

    if spec.action == "detach_disk" and spec.volume_name is not None:
        await _detach_disk(repos, vm, spec.storage_pool_uuid, spec.volume_name)
        return

    if spec.action == "attach_nic" and spec.nic is not None:
        hw = dict(vm.hardware or {})
        extras = list(hw.get("extra_nics", []))
        extras.append(spec.nic.model_dump(mode="json", exclude={"slot", "network_uuid", "mac"}))

        hw["extra_nics"] = extras
        vm.hardware = hw
        return

    if spec.action == "detach_nic" and spec.nic is not None:
        await repos.storage.trim_extra_ports(vm.id, max(0, spec.nic.slot - 1))
        hw = dict(vm.hardware or {})
        extras = list(hw.get("extra_nics", []))
        if extras:
            extras.pop()
            hw["extra_nics"] = extras
            vm.hardware = hw


async def live_migrated(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Update VM host placement and settle ``MigrationOperation`` status on completion.

    :param repos: transaction repositories.
    :param vm: migrated VM row.
    :param task: finished ``LIVE_MIGRATE`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    spec = LiveMigrateSpec.model_validate(task.command["live_migrate"])
    op = await repos.resilience.get_migration_by_task(task.id)
    if outcome.succeeded and not spec.dry_run:
        vm.node_id = spec.target_node_id

    if op is not None:
        op.state = "completed" if outcome.succeeded else "failed"
        op.progress_percent = 100 if outcome.succeeded else op.progress_percent
        op.completed_at = outcome.now
        op.error_message = None
        if not outcome.succeeded:
            op.error_message = outcome.response.message if outcome.response else "migration failed"


async def ft_configured(
    repos: SettlementRepos,
    vm: ManagedVm,
    task: OperationTask,
    outcome: SettlementOutcome,
) -> None:
    """
    Update Fault Tolerance pair state and promote secondary primary node on failover.

    :param repos: transaction repositories.
    :param vm: protected VM row.
    :param task: finished ``FT_CONFIGURE`` task.
    :param outcome: terminal command status, timestamp and agent reply.
    """
    spec = FtConfigureSpec.model_validate(task.command["ft_configure"])
    pair = await repos.resilience.get_ft_pair_for_vm(vm.id)
    if pair is None:
        return

    pair.updated_at = outcome.now
    if not outcome.succeeded:
        pair.state = "degraded"
        pair.error_message = outcome.response.message if outcome.response else "fault tolerance command failed"
        return

    pair.error_message = None
    if spec.action == "enable":
        pair.state = "protected"
    elif spec.action == "disable":
        pair.state = "disabled"
    elif spec.action == "failover":
        vm.node_id = pair.secondary_node_id
        pair.primary_node_id = pair.secondary_node_id
        pair.state = "failed_over"


async def _detach_disk(repos: SettlementRepos, vm: ManagedVm, pool_uuid: UUID | None, volume_name: str) -> None:
    """
    Mark a detached owned data disk ``RETAINED`` or settle its attachment ``DETACHED``.

    :param repos: transaction repositories.
    :param vm: target VM.
    :param pool_uuid: optional pool UUID.
    :param volume_name: volume filename on disk.
    """
    pool = await repos.ops.get_pool_by_node_uuid(vm.node_id, pool_uuid) if pool_uuid else None
    for disk in await repos.vms.disks(vm.id):
        matches_disk = disk.volume_name == volume_name and (pool is None or disk.pool_id == pool.id)
        if matches_disk:
            disk.state = "RETAINED"

    attachments = await repos.storage.active_attachments_for_vm(vm.id)
    detached = {
        att.disk_id
        for att, _disk in attachments
        if f"-data{att.slot}." in volume_name or volume_name.endswith(".qcow2")
    }
    if detached:
        await repos.storage.settle_vm_attachments(
            vm.id,
            AttachmentTransition(to_state="DETACHED", only_states=ACTIVE_ATTACHMENT_STATES, only_disk_ids=detached),
        )
