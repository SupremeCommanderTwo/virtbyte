"""
Disk QoS tuning, filesystem TRIM space reclamation, policy compliance scanning, and storage source discovery.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.sdrs import evaluate_disk_compliance
from virtbyte_backend.domain.storage_compliance import DiskComplianceFacts, PolicyComplianceFacts
from virtbyte_backend.errors import (
    DiskNotFoundError,
    NodeNotFoundError,
    NodeUnavailableError,
    StoragePolicyNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.models import ManagedVm, StoragePolicy, StoragePool, VirtualDisk
from virtbyte_backend.models.projections import DiskRecord
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.storage_clusters import StorageClusterRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.provisioning import DiskView
from virtbyte_backend.schemas.storage_clusters import (
    DiskComplianceView,
    DiskQosUpdateRequest,
    DiskReclaimRequest,
    StorageComplianceSummary,
    StorageSourceDiscoverRequest,
)
from virtbyte_backend.services.storage_ops.port import StorageAgentPort
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.storage import (
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
)

__all__ = ["DiskControlService"]


class DiskControlService:
    """
    Coordinates storage policy compliance, per-disk I/O QoS, TRIM reclamation, and pool source discovery.
    """

    def __init__(self, session: AsyncSession, agents: StorageAgentPort | None) -> None:
        """
        Initialise disk-control & compliance service.

        :param session: request-scoped SQLAlchemy async session.
        :param agents: mTLS agent client or stub, if configured.
        """
        self._agents = agents
        self._repo = StorageClusterRepository(session)
        self._ops = StorageOpsRepository(session)
        self._nodes = NodeRepository(session)
        self._vms = ManagedVmRepository(session)

    async def scan_policy_compliance(self, *, project_id: UUID | None = None) -> StorageComplianceSummary:
        """
        Evaluate policy compliance for all READY disks bound to a ``StoragePolicy``.

        :param project_id: optional project scope filter.
        """
        rows = await self._repo.list_disks_with_policies(project_id=project_id)
        items: list[DiskComplianceView] = []
        for disk, vm, pool, policy in rows:
            if policy is None:
                continue

            items.append(_disk_compliance(disk, vm, pool, policy))

        compliant_count = sum(1 for item in items if item.compliant)
        return StorageComplianceSummary(
            total_checked=len(items),
            compliant_count=compliant_count,
            drifted_count=len(items) - compliant_count,
            items=items,
        )

    async def update_disk_qos(
        self,
        project_id: UUID,
        vm_id: UUID,
        disk_id: UUID,
        body: DiskQosUpdateRequest,
    ) -> DiskView:
        """
        Persist disk QoS limits / policy binding and push live block I/O tune to host agent if active.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param disk_id: virtual disk UUID.
        :param body: desired QoS caps and optional storage policy UUID.
        """
        vm = await self._vms.find(project_id, vm_id)
        if vm is None or vm.deleted_at is not None:
            raise VmNotFoundError(str(vm_id))

        disk = await self._ops.lock_vm_disk(project_id, vm_id, disk_id)
        if disk is None:
            raise DiskNotFoundError(str(disk_id))

        await self._apply_storage_policy(disk, body)

        if body.read_iops_sec is not None:
            disk.read_iops_sec = body.read_iops_sec

        if body.write_iops_sec is not None:
            disk.write_iops_sec = body.write_iops_sec

        if body.read_bytes_sec is not None:
            disk.read_bytes_sec = body.read_bytes_sec

        if body.write_bytes_sec is not None:
            disk.write_bytes_sec = body.write_bytes_sec

        if body.thin_provisioned is not None:
            disk.thin_provisioned = body.thin_provisioned

        await self._push_disk_qos_to_agent(vm, disk)
        return DiskView.of(DiskRecord(disk, vm))

    async def reclaim_disk(
        self,
        project_id: UUID,
        vm_id: UUID,
        disk_id: UUID,
        body: DiskReclaimRequest,
    ) -> DiskReclaimResult:
        """
        Trigger TRIM/UNMAP guest filesystem reclamation on the VM hosting ``disk_id``.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param disk_id: virtual disk UUID.
        :param body: optional guest mount point and minimum extent size.
        """
        vm = await self._vms.find(project_id, vm_id)
        if vm is None or vm.deleted_at is not None:
            raise VmNotFoundError(str(vm_id))

        disk = await self._ops.get_disk_by_id(disk_id)
        wrong_disk = disk is None or disk.vm_id != vm_id or disk.project_id != project_id
        if wrong_disk:
            raise DiskNotFoundError(str(disk_id))

        node = await self._nodes.get(vm.node_id)
        if node is None:
            raise NodeNotFoundError(str(vm.node_id))

        if self._agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        if node.revoked or CAPABILITY_STORAGE_ADMIN not in node.capabilities:
            raise NodeUnavailableError(f"node {node.name} does not advertise {CAPABILITY_STORAGE_ADMIN}")

        spec = DiskReclaimSpec(
            libvirt_uuid=vm.libvirt_uuid,
            mount_point=body.mount_point,
            minimum_bytes=body.minimum_bytes,
        )
        return await self._agents.reclaim_disk_filesystems(node.endpoint, pin=node.certificate_sha256, spec=spec)

    async def discover_sources(self, body: StorageSourceDiscoverRequest) -> list[StorageSourceEntry]:
        """
        Probe a host node via libvirt for NFS exports, iSCSI IQNs, or LVM volume groups.

        :param body: target node UUID and backend pool type.
        """
        node = await self._nodes.get(body.node_id)
        if node is None:
            raise NodeNotFoundError(str(body.node_id))

        if self._agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        node_unavailable = node.revoked or CAPABILITY_STORAGE_ADMIN not in node.capabilities
        if node_unavailable:
            raise NodeUnavailableError(f"node {node.name} is unavailable for storage discovery")

        spec = StorageSourceDiscoverSpec(
            pool_type=body.pool_type,
            source_host=body.source_host,
            source_port=body.source_port,
        )
        return await self._agents.discover_storage_sources(node.endpoint, pin=node.certificate_sha256, spec=spec)

    async def _apply_storage_policy(self, disk: VirtualDisk, body: DiskQosUpdateRequest) -> None:
        """
        Update policy binding and apply its defaults where explicit limits are absent.

        :param disk: Locked virtual disk.
        :param body: Requested QoS and optional policy selection.
        :raises StoragePolicyNotFoundError: If the selected policy is missing.
        :return: None after applying the requested policy change.
        """
        if "storage_policy_id" not in body.model_fields_set:
            return

        if body.storage_policy_id is None:
            disk.storage_policy_id = None
            return

        policy = await self._ops.get_policy(body.storage_policy_id)
        if policy is None:
            raise StoragePolicyNotFoundError(str(body.storage_policy_id))

        disk.storage_policy_id = policy.id
        if body.read_iops_sec is None and policy.read_iops_sec is not None:
            disk.read_iops_sec = policy.read_iops_sec

        if body.write_iops_sec is None and policy.write_iops_sec is not None:
            disk.write_iops_sec = policy.write_iops_sec

    async def _push_disk_qos_to_agent(self, vm: ManagedVm, disk: VirtualDisk) -> None:
        """
        Best-effort sync of per-disk I/O QoS caps to an online host agent when configured.

        :param vm: owning ``ManagedVm``.
        :param disk: updated ``VirtualDisk``.
        """
        if self._agents is None:
            return

        node = await self._nodes.get(vm.node_id)
        if node is None:
            return

        node_unavailable = node.revoked or CAPABILITY_STORAGE_ADMIN not in node.capabilities
        if node_unavailable:
            return

        target = "vda" if disk.role == "root" else f"vd{chr(ord('a') + min(25, max(1, disk.slot)))}"
        guest_state = await self._vms.guest_state(vm)
        live = guest_state in ("running", "paused")
        spec = DiskIoTuneSpec(
            libvirt_uuid=vm.libvirt_uuid,
            device_target=target,
            read_iops_sec=disk.read_iops_sec or 0,
            write_iops_sec=disk.write_iops_sec or 0,
            read_bytes_sec=disk.read_bytes_sec or 0,
            write_bytes_sec=disk.write_bytes_sec or 0,
            live=live,
        )
        await self._agents.apply_disk_io_tune(node.endpoint, pin=node.certificate_sha256, spec=spec)


def _disk_compliance(disk: VirtualDisk, vm: ManagedVm, pool: StoragePool, policy: StoragePolicy) -> DiskComplianceView:
    """
    Compare one disk against its storage policy and render the result.

    :param disk: managed disk row.
    :param vm: owning VM.
    :param pool: actual storage pool.
    :param policy: effective policy.
    """
    res = evaluate_disk_compliance(
        DiskComplianceFacts(disk.id, vm.id, pool.id, pool.type, disk.read_iops_sec, disk.write_iops_sec),
        PolicyComplianceFacts(
            policy.id, policy.name, list(policy.pool_types), policy.read_iops_sec, policy.write_iops_sec
        ),
    )
    return DiskComplianceView(
        disk_id=res.disk_id,
        vm_id=res.vm_id,
        vm_name=vm.display_name or vm.name,
        pool_id=res.pool_id,
        pool_name=pool.name,
        pool_type=pool.type,
        policy_id=res.policy_id,
        policy_name=res.policy_name,
        compliant=res.compliant,
        reasons=list(res.reasons),
    )
