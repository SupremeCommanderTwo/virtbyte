"""
Shared admission and command construction for manual and scheduled VM backups.
"""

from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import UserResourceUsage
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.errors import BackupNameTakenError, BackupStateError, InvalidRequestError, QuotaExceededError
from virtbyte_backend.models import ManagedVm, Node, OperationTask, Project, VirtualDisk, VmBackup
from virtbyte_backend.repositories.backups import BackupRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.backups import BackupAccepted
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_contracts.agent import CAPABILITY_BACKUP
from virtbyte_contracts.commands import BackupDiskSpec, BackupSpec, CommandKind, HardwareProfile

__all__ = [
    "MAX_NAME_LENGTH",
    "BackupCreationCoordinator",
    "BackupDraft",
    "clean_backup_label",
    "replayed_backup",
    "require_backup_node",
]

MIB: Final[int] = 1 << 20
MAX_NAME_LENGTH: Final[int] = 128


@dataclass(frozen=True, slots=True)
class BackupDraft:
    """
    Backup label, ownership, quiescing policy and optional originating schedule.
    """

    name: str
    owner_user_id: UUID | None
    quiesce: bool = False
    schedule_id: UUID | None = None


class BackupCreationCoordinator:
    """
    Reserve and queue a backup through the same admission path for manual and scheduled requests.
    """

    def __init__(self, session: AsyncSession, admission: Admission) -> None:
        """
        Initialise backup admission dependencies.

        :param session: current database transaction.
        :param admission: VM locking and durable task helper.
        """
        self._backups = BackupRepository(session)
        self._enterprise = EnterpriseRepository(session)
        self._vms = ManagedVmRepository(session)
        self._storage = StorageRepository(session)
        self._admission = admission

    async def queue(
        self, project: Project, vm: ManagedVm, node: Node, draft: BackupDraft
    ) -> tuple[VmBackup, OperationTask]:
        """
        Check name and quota, persist the backup and queue its command under the project and VM locks.

        :param project: locked owning project.
        :param vm: locked target VM.
        :param node: ready host node.
        :param draft: requested backup metadata.
        """
        await self._admission.require_idle(vm)
        if await self._backups.name_taken(vm.id, draft.name):
            raise BackupNameTakenError(draft.name)

        disks = await _collect_backup_disks(self._vms, self._storage, vm)
        owner = draft.owner_user_id if draft.owner_user_id is not None else vm.owner_user_id
        await self._require_quota(project, owner, disks)

        backup = VmBackup(
            project_id=project.id,
            owner_user_id=owner,
            vm_id=vm.id,
            node_id=node.id,
            schedule_id=draft.schedule_id,
            name=draft.name,
            state="QUEUED",
            disks=[disk.model_dump(mode="json") for disk in disks],
            config=_vm_backup_config(vm),
        )
        await self._backups.add(backup)
        spec = BackupSpec(backup_id=backup.id, disks=disks, quiesce=draft.quiesce)
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.BACKUP_CREATE, spec))
        return backup, task

    async def _require_quota(self, project: Project, owner: UUID | None, disks: list[BackupDiskSpec]) -> None:
        """
        Validate the project's and owner's backup quota against the estimated backup size.

        :param project: locked project.
        :param owner: resource owner UUID if known.
        :param disks: disks included in the backup.
        """
        used_backup_bytes = await self._enterprise.project_backup_bytes(project.id)
        estimated = sum(disk.size_bytes or 0 for disk in disks)
        if used_backup_bytes + estimated > project.max_backup_bytes:
            raise QuotaExceededError("backup_space")

        await self._admission.require_user_quota(owner, project.id, UserResourceUsage(backup_bytes=estimated))


def clean_backup_label(name: str) -> str:
    """
    Trim and validate a backup or schedule name.

    :param name: raw label.
    """
    label = name.strip()
    if not 1 <= len(label) <= MAX_NAME_LENGTH:
        raise InvalidRequestError("the name must be 1 to 128 characters")

    return label


def replayed_backup(task: OperationTask) -> BackupAccepted:
    """
    Reconstruct acceptance view for a replayed idempotent backup creation request.

    :param task: existing operation task.
    """
    backup_id = UUID(task.command["backup"]["backup_id"])
    return BackupAccepted.for_backup(task, backup_id, replayed=True)


async def require_backup_node(admission: Admission, vm: ManagedVm, expected_generation: int) -> Node:
    """
    Validate VM generation, live platform origin, and backup capability on its node.

    :param admission: shared VM/node admission helper.
    :param vm: locked managed VM.
    :param expected_generation: caller generation.
    """
    require_current(vm, expected_generation)
    invalid_vm = not vm.adopted or vm.deleted_at is not None or vm.origin != "provisioned"
    if invalid_vm:
        raise BackupStateError("only active platform-created VMs support backups")

    return await admission.ready_node(vm.node_id, CommandKind.BACKUP_CREATE, CAPABILITY_BACKUP)


def _vm_backup_config(vm: ManagedVm) -> dict[str, object]:
    """
    Capture VM compute/hardware metadata for auditability alongside the backup.

    :param vm: managed VM row.
    """
    return {
        "vcpus": vm.vcpus,
        "memory_mib": vm.memory_bytes // MIB,
        "hardware": HardwareProfile.model_validate(vm.hardware or {}).model_dump(mode="json"),
    }


async def _collect_backup_disks(
    vms: ManagedVmRepository, storage: StorageRepository, vm: ManagedVm
) -> list[BackupDiskSpec]:
    """
    Resolve root and owned data disks of ``vm`` into contract ``BackupDiskSpec`` items.

    :param vms: managed VM repository.
    :param storage: storage pool repository.
    :param vm: locked managed VM.
    :return: Root and owned data disks of ``vm`` into contract ``BackupDiskSpec`` items.
    """
    specs: list[BackupDiskSpec] = []
    for disk in await vms.disks(vm.id):
        if disk.role not in ("root", "data") or disk.state == "RELEASED":
            continue

        specs.append(await _backup_disk_spec(storage, disk))

    if not any(disk.role == "root" for disk in specs):
        raise BackupStateError("VM has no ready root disk to back up")

    return sorted(specs, key=lambda d: (0 if d.role == "root" else 1, d.slot))


async def _backup_disk_spec(storage: StorageRepository, disk: VirtualDisk) -> BackupDiskSpec:
    """
    Resolve a backup disk, refusing to omit a disk that cannot be backed up.

    :param storage: storage pool repository.
    :param disk: owned root or data disk.
    :return: A backup disk, refusing to omit a disk that cannot be backed up.
    """
    if disk.state != "READY":
        raise BackupStateError(f"disk {disk.volume_name} is not ready")

    pool = await storage.pool(disk.pool_id)
    if pool is None:
        raise BackupStateError(f"storage pool for disk {disk.volume_name} is unavailable")

    role: Literal["root", "data"] = "root" if disk.role == "root" else "data"
    return BackupDiskSpec(
        role=role,
        slot=disk.slot,
        storage_pool_uuid=pool.pool_uuid,
        volume_name=disk.volume_name,
        size_bytes=disk.capacity_bytes,
    )
