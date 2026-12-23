"""
Same-node cross-pool VM disk migration orchestration.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.placement import SUPPORTED_POOL_TYPES
from virtbyte_backend.domain.storage import pool_matches_policy
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    DiskMoveError,
    DiskNotFoundError,
    HostPoolNotFoundError,
    StoragePolicyMismatchError,
)
from virtbyte_backend.models import ManagedVm, StoragePool, VirtualDisk
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import ManagementService, require_live
from virtbyte_backend.services.storage_ops.isos import IsoLibraryCoordinator
from virtbyte_contracts.agent import CAPABILITY_CONFIGURE
from virtbyte_contracts.commands import CommandKind, ConfigureSpec, DiskMoveSpec

__all__ = ["DiskMoveCoordinator", "DiskMoveInput"]


@dataclass(frozen=True, slots=True)
class DiskMoveInput:
    """
    Destination pool, observed VM generation and online migration mode.
    """

    target_pool_id: UUID
    expected_generation: int
    live: bool = False


class DiskMoveCoordinator:
    """
    Validates and queues durable same-node storage pool disk moves for stopped VMs.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        isos: IsoLibraryCoordinator,
    ) -> None:
        """
        Initialise the disk-move coordinator.

        :param session: shared request database session.
        :param admission: VM lock and task queueing helper.
        :param management: stopped-VM layout helper.
        :param isos: ISO library coordinator.
        """
        self._ops = StorageOpsRepository(session)
        self._storage = StorageRepository(session)
        self._admission = admission
        self._management = management
        self._isos = isos

    async def move_disk(
        self,
        vm_ref: VmRef,
        disk_id: UUID,
        *,
        body: DiskMoveInput,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Move an owned virtual disk onto another same-node storage pool (offline or live Storage vMotion).
        :param vm_ref: project-scoped VM identity.

        :param disk_id: virtual disk UUID.
        :param body: disk move destination and execution options.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        target_pool_id, expected_generation, live = body.target_pool_id, body.expected_generation, body.live
        op = "vm.disk_live_move" if live else "vm.disk_move"
        digest = fingerprint(
            vm=vm_ref.vm_id,
            disk=disk_id,
            target_pool=target_pool_id,
            generation=expected_generation,
            live=live,
            op=op,
        )
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, op, digest)
        replay = await self._admission.replayed(vm_ref.project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_live(vm)
        require_current(vm, expected_generation)
        node = await self._admission.ready_node(vm.node_id, CommandKind.DISK_MOVE, CAPABILITY_CONFIGURE)
        if not live:
            await self._management.require_stopped(vm)

        disk = await self._lock_movable_disk(vm_ref.project_id, vm, disk_id, target_pool_id)
        source_pool, target_pool = await self._validate_move_pools(vm, disk, target_pool_id)
        configure = await self._build_moved_configure(vm, disk, target_pool)

        move_spec = DiskMoveSpec(
            disk_id=disk.id,
            volume_name=disk.volume_name,
            source_pool_uuid=source_pool.pool_uuid,
            target_pool_uuid=target_pool.pool_uuid,
            capacity_bytes=disk.capacity_bytes,
            configure=configure,
            live=live,
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.DISK_MOVE, move_spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def _lock_movable_disk(
        self, project_id: UUID, vm: ManagedVm, disk_id: UUID, target_pool_id: UUID
    ) -> VirtualDisk:
        """
        Lock one owned disk and ensure it is movable to ``target_pool_id``.

        :param project_id: project UUID.
        :param vm: locked VM.
        :param disk_id: virtual disk UUID.
        :param target_pool_id: destination pool UUID.
        """
        disk = await self._ops.lock_vm_disk(project_id, vm.id, disk_id)
        if disk is None:
            raise DiskNotFoundError(str(disk_id))

        if disk.role not in ("root", "data"):
            raise DiskMoveError("only root or data disks can be moved")

        if disk.state != "READY":
            raise DiskMoveError(f"disk is in state {disk.state}")

        if disk.pool_id == target_pool_id:
            raise DiskMoveError("disk already resides on target pool")

        return disk

    async def _validate_move_pools(
        self, vm: ManagedVm, disk: VirtualDisk, target_pool_id: UUID
    ) -> tuple[StoragePool, StoragePool]:
        """
        Verify source and target pools share ``vm.node_id``, fit ``disk.capacity_bytes`` and satisfy policy.

        :param vm: locked VM.
        :param disk: locked virtual disk.
        :param target_pool_id: destination storage pool UUID.
        """
        source_pool = await self._storage.pool(disk.pool_id)
        target_pool = await self._storage.pool(target_pool_id)
        if source_pool is None or target_pool is None:
            raise HostPoolNotFoundError(str(target_pool_id))

        if target_pool.node_id != vm.node_id:
            raise DiskMoveError("target pool must reside on the same node")

        if target_pool.state != "running" or target_pool.type not in SUPPORTED_POOL_TYPES:
            raise DiskMoveError("target pool is not an active storage pool")

        free = target_pool.available_bytes - await self._storage.reserved_bytes(target_pool.id)
        if free < disk.capacity_bytes:
            raise DiskMoveError("insufficient free capacity on target pool")

        if vm.storage_policy_id is not None:
            policy = await self._ops.get_policy(vm.storage_policy_id)
            if policy is not None:
                policy_types = list(policy.pool_types)
                if not pool_matches_policy(target_pool.type, policy_types):
                    raise StoragePolicyMismatchError(f"requires pool type in {policy_types}")

        return source_pool, target_pool

    async def _build_moved_configure(
        self, vm: ManagedVm, moved_disk: VirtualDisk, target_pool: StoragePool
    ) -> ConfigureSpec:
        """
        Build a ``ConfigureSpec`` reflecting ``moved_disk`` relocated to ``target_pool``.

        :param vm: locked VM.
        :param moved_disk: disk being moved.
        :param target_pool: destination storage pool.
        :return: A ``ConfigureSpec`` reflecting ``moved_disk`` relocated to ``target_pool``.
        """
        iso = await self._management.iso_source(vm)
        spec = await self._isos.build_current_configure(vm, iso=iso)
        pool_map = dict(spec.owned_disk_pools)
        if moved_disk.role == "root":
            root_uuid = target_pool.pool_uuid
            pool_map.pop(moved_disk.volume_name, None)
        else:
            root_uuid = spec.storage_pool_uuid
            pool_map[moved_disk.volume_name] = target_pool.pool_uuid

        return spec.model_copy(update={"storage_pool_uuid": root_uuid, "owned_disk_pools": pool_map})
