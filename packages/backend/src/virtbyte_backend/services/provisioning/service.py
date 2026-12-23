"""
Facade service for VM provisioning, placement scheduling, and retained disk queries.
"""

from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.list_queries import AttachableDiskQuery, DiskQuery
from virtbyte_backend.domain.operation_context import CreationContext
from virtbyte_backend.domain.placement import HostFacts
from virtbyte_backend.errors import PairInvalidError
from virtbyte_backend.models import Node, VirtualDisk
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.placement_capacity import PlacementCapacityView, PlacementPreflightResponse
from virtbyte_backend.schemas.provisioning import CandidatePair, DiskPage, DiskView, VmSpec
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.provisioning.placement import PlacementPolicy, PlacementRequest, ProvisioningPlacement
from virtbyte_backend.services.provisioning.preflight import ProvisioningPreflight

__all__ = ["MAX_PAIRS", "ProvisioningService"]

MAX_PAIRS: Final[int] = 16


class ProvisioningService:
    """
    Places and reserves new VMs; the task engine and agent create them.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        policy: PlacementPolicy,
        clock: Clock,
    ) -> None:
        """
        Create the service.

        :param session: the request's database session.
        :param admission: project locks, quotas, idempotency and task records.
        :param policy: node freshness and virtualization requirements.
        :param clock: source of current time.
        """
        self._placement = ProvisioningPlacement(session, admission, policy, clock)
        self._disks = self._placement.disks
        self._facts = self._placement.facts
        self._preflight = ProvisioningPreflight(session, self._facts, require_kvm=policy.require_kvm)

    async def provision(
        self,
        project_id: UUID,
        new: VmSpec,
        pair: CandidatePair,
        *,
        context: CreationContext,
    ) -> TaskAccepted:
        """
        Reserve and queue a VM on exactly the named pool and network.

        :param project_id: the project that will own the VM.
        :param new: the VM.
        :param pair: the pool and network, which must share a node.
        :param context: actor, request correlation ID, idempotency key and resource owner.
        :raises ProjectMissingError: if the project does not exist.
        :raises PairInvalidError: if the pool or network is unknown or on two nodes.
        :raises ImageUnavailableError: if the image does not qualify.
        :raises QuotaExceededError: if a project limit would be exceeded.
        :raises PlacementRefusedError: if the pair cannot take the VM.
        :return: The accepted task, including its replay status.
        """
        return await self._placement.place(project_id, PlacementRequest(new, [pair], "vm.provision"), context)

    async def schedule(
        self,
        project_id: UUID,
        new: VmSpec,
        pairs: list[CandidatePair],
        *,
        context: CreationContext,
    ) -> TaskAccepted:
        """
        Choose the best acceptable pair among the candidates, then reserve it.

        CandidatePair order and duplicates do not matter. The choice is committed with the
        reservation, so a retry never moves the VM even if capacity changed since.

        :param project_id: the project that will own the VM.
        :param new: the VM.
        :param pairs: 1 to 16 candidate pairs.
        :param context: actor, request correlation ID, idempotency key and resource owner.
        :raises PairInvalidError: if a pair is unknown, split across nodes, or too many.
        :raises PlacementRefusedError: if no candidate is acceptable.
        :return: The accepted task, including its replay status.
        """
        unique = sorted(set(pairs), key=lambda p: (str(p.storage_pool_id), str(p.network_id)))
        if not 1 <= len(unique) <= MAX_PAIRS:
            raise PairInvalidError("between 1 and 16 distinct candidates are allowed")

        return await self._placement.place(project_id, PlacementRequest(new, unique, "vm.schedule"), context)

    async def placement_capacity(self, project_id: UUID) -> PlacementCapacityView:
        """
        Return read-only per-node, per-pool, and per-network headroom for pre-save validation.

        :param project_id: owning project UUID.
        :raises ProjectMissingError: if the project does not exist.
        :return: Read-only per-node, per-pool, and per-network headroom for pre-save validation.
        """
        return await self._preflight.capacity(project_id)

    async def preflight(
        self,
        project_id: UUID,
        new: VmSpec,
        pairs: list[CandidatePair],
        *,
        owner_user_id: UUID | None = None,
    ) -> PlacementPreflightResponse:
        """
        Validate quotas, image sizing, attached disks, and candidate placement without locking.

        :param project_id: owning project UUID.
        :param new: VM configuration specification.
        :param pairs: requested candidates, or empty to inspect all active same-node pairs.
        :param owner_user_id: optional creator user UUID checked against personal quotas.
        :raises ProjectMissingError: if the project does not exist.
        """
        return await self._preflight.preflight(project_id, new, pairs, owner_user_id=owner_user_id)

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
        return await self._disks.list_disks(project_id, query)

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
        return await self._disks.list_attachable_disks(project_id, query)

    async def get_disk(self, project_id: UUID, disk_id: UUID) -> DiskView:
        """
        Return one disk's full metadata, active attachment and retention fence/receipt status.

        :param project_id: the project.
        :param disk_id: the disk.
        :raises DiskNotFoundError: if no such disk exists in the project.
        :return: One disk's full metadata, active attachment and retention fence/receipt status.
        """
        return await self._disks.get_disk(project_id, disk_id)

    async def host_facts(self, node: Node, exclude_vm: UUID | None = None) -> HostFacts:
        """
        Collect what placement needs to know about a node.

        :param node: the node, locked.
        :param exclude_vm: a managed VM to leave out, when it is the one being resized.
        """
        return await self._facts.host_facts(node, exclude_vm=exclude_vm)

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
        """
        return await self._disks.lock_and_validate_attachable_disks(
            project_id, disk_ids, required_pool_id=required_pool_id
        )

    async def create_fences(self, project_id: UUID, target_vm_id: UUID, disks: list[VirtualDisk]) -> None:
        """
        Insert permanent source-VM cleanup fences for any origin VM not yet fenced.

        :param project_id: the project.
        :param target_vm_id: target VM reusing the retained disks.
        :param disks: newly attached retained disks.
        """
        await self._disks.create_fences(project_id, target_vm_id, disks)

    async def free_mac(self) -> str:
        """
        Return a locally administered MAC address that no port uses.

        :return: A locally administered MAC address that no port uses.
        """
        return await self._disks.free_mac()
