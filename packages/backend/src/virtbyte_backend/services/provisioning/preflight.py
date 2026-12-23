"""
Read-only capacity snapshot and pre-flight VM placement validation without DB locks.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import Quota as ComputeQuota
from virtbyte_backend.domain.compute import (
    UserResourceUsage,
    hardware_sizing_refusal,
    over_quota,
)
from virtbyte_backend.domain.identity_inputs import OwnerScope
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.placement import (
    GIB,
    HOST_MEMORY_RESERVE,
    SUPPORTED_ARCHITECTURE,
    SUPPORTED_POOL_TYPES,
    HostFacts,
    Wanted,
)
from virtbyte_backend.errors import ProjectMissingError, UserQuotaExceededError
from virtbyte_backend.models import ImageVersion, Project, StoragePolicy
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.storage import (
    StorageRepository,
    list_all_networks,
    list_all_pools,
    reserved_bytes_by_pool,
)
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.user_quotas import UserQuotaRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.placement_capacity import (
    CandidatePreflightView,
    NetworkCapacityView,
    NodeCapacityView,
    PlacementCapacityView,
    PlacementPreflightResponse,
)
from virtbyte_backend.schemas.provisioning import CandidatePair, VmSpec
from virtbyte_backend.services.provisioning.facts import PlacementFacts
from virtbyte_backend.services.provisioning.preflight_helpers import (
    CandidateFacts,
    PlacementRequirements,
    judge_candidate,
    node_view,
    pool_view,
    resolve_pairs,
)
from virtbyte_backend.services.provisioning.reservation import MIB
from virtbyte_backend.services.user_quotas import enforce_user_quota
from virtbyte_contracts.commands import MAX_SEED_BYTES

__all__ = ["ProvisioningPreflight"]


class ProvisioningPreflight:
    """
    Computes live host capacity snapshots and validates VM placement without side effects.
    """

    def __init__(self, session: AsyncSession, facts: PlacementFacts, *, require_kvm: bool) -> None:
        """
        Initialise the read-only preflight helper.

        :param session: request database session.
        :param facts: shared host/pool fact collector.
        :param require_kvm: whether KVM acceleration is mandatory for placement.
        """
        self._session = session
        self._projects = ProjectRepository(session)
        self._vms = ManagedVmRepository(session)
        self._nodes = NodeRepository(session)
        self._storage = StorageRepository(session)

        self._images = ImageRepository(session)
        self._ops = StorageOpsRepository(session)
        self._user_quotas = UserQuotaRepository(session)
        self._facts = facts
        self._require_kvm = require_kvm

    async def capacity(self, project_id: UUID) -> PlacementCapacityView:
        """
        Return non-sensitive per-node, per-pool, and per-network capacity headroom.

        :param project_id: project UUID context checked for existence.
        :raises ProjectMissingError: if the project does not exist.
        :return: Non-sensitive per-node, per-pool, and per-network capacity headroom.
        """
        project = await self._projects.get(project_id)
        if project is None:
            raise ProjectMissingError(str(project_id))

        nodes = await self._nodes.active()
        active_node_ids = {node.id for node in nodes}
        reserved_map = await reserved_bytes_by_pool(self._session)

        node_views: list[NodeCapacityView] = []
        for node in nodes:
            host = await self._facts.host_facts(node)
            node_views.append(node_view(node, host))

        pool_views = [
            pool_view(pool, reserved_map.get(pool.id, 0))
            for pool in await list_all_pools(self._session)
            if pool.node_id in active_node_ids
        ]
        network_views = [
            NetworkCapacityView(id=net.id, node_id=net.node_id, name=net.name, active=net.active)
            for net in await list_all_networks(self._session)
            if net.node_id in active_node_ids
        ]
        return PlacementCapacityView(
            require_kvm=self._require_kvm,
            host_memory_reserve_bytes=HOST_MEMORY_RESERVE,
            supported_architecture=SUPPORTED_ARCHITECTURE,
            supported_pool_types=sorted(SUPPORTED_POOL_TYPES),
            nodes=node_views,
            pools=pool_views,
            networks=network_views,
        )

    async def preflight(
        self,
        project_id: UUID,
        new: VmSpec,
        pairs: list[CandidatePair],
        *,
        owner_user_id: UUID | None = None,
    ) -> PlacementPreflightResponse:
        """
        Evaluate quotas, image sizing, attached disks, policy, and candidate fit in memory.

        :param project_id: target project UUID.
        :param new: candidate VM specification.
        :param pairs: candidate pool/network pairs, or empty to inspect all same-node pairs.
        :param owner_user_id: acting creator user UUID checked against personal quotas.
        :raises ProjectMissingError: if the project does not exist.
        """
        project = await self._projects.get(project_id)
        if project is None:
            raise ProjectMissingError(str(project_id))

        hw_error = hardware_sizing_refusal(new.vcpus, new.memory_mib, new.hardware)
        quota_err = await self._quota_error(project, new, owner_user_id)
        image, image_err = await self._image_error(project_id, new)
        policy, policy_err = await self._policy_error(new.storage_policy_id)
        required_pool_id, attached_err = await self._attached_error(project_id, list(new.attached_disk_ids))

        global_errors = [
            error for error in (hw_error, quota_err, image_err, policy_err, attached_err) if error is not None
        ]
        wanted = Wanted(
            name=new.name,
            vcpus=new.vcpus,
            memory_bytes=new.memory_mib * MIB,
            disk_bytes=(new.disk_gib + sum(new.data_disk_gib)) * GIB + (MAX_SEED_BYTES if new.cloud_init else 0),
            from_image=image is not None,
            cloud_init=new.cloud_init is not None,
            require_kvm=self._require_kvm,
        )
        requirements = PlacementRequirements(wanted, policy, required_pool_id)
        candidate_views = await self._evaluate_candidates(pairs, requirements)
        if not pairs and not candidate_views:
            global_errors.append("no active pool and network pairs exist on any node")

        ok = not global_errors and any(item.fit for item in candidate_views)
        return PlacementPreflightResponse(ok=ok, global_errors=global_errors, candidates=candidate_views)

    async def _quota_error(
        self,
        project: Project,
        new: VmSpec,
        owner_user_id: UUID | None,
    ) -> str | None:
        """
        Return project or personal quota refusal message without locking rows.

        :param project: project with quota ceilings.
        :param new: VM spec.
        :param owner_user_id: optional user UUID.
        :return: Project or personal quota refusal message without locking rows.
        """
        used = await self._vms.usage(project.id)
        exceeded = over_quota(
            ComputeQuota(project.max_vms, project.max_vcpus, project.max_memory_bytes),
            used,
            new.vcpus,
            new.memory_mib * MIB,
        )
        if exceeded is not None:
            return f"project quota exceeded ({exceeded})"

        total_disk = (new.disk_gib + sum(new.data_disk_gib)) * GIB
        delta = UserResourceUsage(vms=1, vcpus=new.vcpus, memory_bytes=new.memory_mib * MIB, disk_bytes=total_disk)
        try:
            await enforce_user_quota(self._user_quotas, OwnerScope(owner_user_id, project.id), delta, lock=False)
        except UserQuotaExceededError as error:
            return str(error)

        return None

    async def _image_error(self, project_id: UUID, new: VmSpec) -> tuple[ImageVersion | None, str | None]:
        """
        Validate image availability, disk size minimum, and cloud-init requirement.

        :param project_id: project UUID.
        :param new: VM spec.
        """
        if new.image_version_id is None:
            if new.cloud_init is not None:
                return None, "cloud-init needs an image that supports it"

            return None, None

        image = await self._images.get(project_id, new.image_version_id)
        if image is None or image.state != ImageState.READY:
            return None, "the image is not a READY version of this project"

        if image.virtual_bytes is None or new.disk_gib * GIB < image.virtual_bytes:
            return image, "the disk is smaller than the image"

        return image, None

    async def _policy_error(self, policy_id: UUID | None) -> tuple[StoragePolicy | None, str | None]:
        """
        Resolve optional storage policy and return an error message if missing.

        :param policy_id: optional policy UUID.
        :return: Optional storage policy and return an error message if missing.
        """
        if policy_id is None:
            return None, None

        policy = await self._ops.get_policy(policy_id)
        if policy is None:
            return None, f"storage policy {policy_id} does not exist"

        return policy, None

    async def _attached_error(self, project_id: UUID, disk_ids: list[UUID]) -> tuple[UUID | None, str | None]:
        """
        Validate retained attached disks share one pool and are retained in this project.

        :param project_id: project UUID.
        :param disk_ids: attached retained disk IDs.
        """
        if not disk_ids:
            return None, None

        fetched = [await self._storage.disk_by_id(project_id, disk_id) for disk_id in disk_ids]
        records = {rec.disk.id: rec.disk for rec in fetched if rec is not None}
        if len(records) != len(set(disk_ids)):
            return None, "one or more requested attached disks do not exist in this project"

        pools = {disk.pool_id for disk in records.values()}
        if len(pools) > 1:
            return None, "all attached disks must reside in the same storage pool"

        for disk in records.values():
            if disk.state != "RETAINED":
                return None, f"disk {disk.volume_name} is not an attachable RETAINED disk"

        return next(iter(pools)), None

    async def _evaluate_candidates(
        self,
        pairs: list[CandidatePair],
        requirements: PlacementRequirements,
    ) -> list[CandidatePreflightView]:
        """
        Judge requested pairs (or every valid node/pool/network combination when empty).

        :param pairs: candidate pool/network pairs.
        :param requirements: VM sizing and storage restrictions.
        """
        active_nodes = {node.id: node for node in await self._nodes.active()}
        pools_by_id = {pool.id: pool for pool in await list_all_pools(self._session) if pool.node_id in active_nodes}
        nets_by_id = {net.id: net for net in await list_all_networks(self._session) if net.node_id in active_nodes}
        reserved_map = await reserved_bytes_by_pool(self._session)

        resolved_pairs = resolve_pairs(pairs, pools_by_id, nets_by_id)

        host_cache: dict[UUID, HostFacts] = {}
        results: list[CandidatePreflightView] = []
        for pool, network in resolved_pairs:
            node = active_nodes[pool.node_id]
            if node.id not in host_cache:
                host_cache[node.id] = await self._facts.host_facts(node)

            facts = CandidateFacts(node, host_cache[node.id], pool, reserved_map.get(pool.id, 0), network)
            results.append(judge_candidate(facts, requirements))

        return results
