"""
Candidate placement evaluation and placement transaction orchestration.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import fingerprint, hardware_sizing_refusal
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.operation_context import CreationContext
from virtbyte_backend.domain.placement import GIB, Fit, NetworkFacts, Wanted, best, judge
from virtbyte_backend.domain.storage import pool_matches_policy
from virtbyte_backend.domain.task_request import TaskRequest, VmReservation
from virtbyte_backend.errors import (
    ImageUnavailableError,
    InvalidRequestError,
    IsoNotFoundError,
    IsoStateError,
    PairInvalidError,
    PlacementRefusedError,
    StoragePolicyMismatchError,
    StoragePolicyNotFoundError,
)
from virtbyte_backend.models import ImageVersion, IsoImage, StoragePolicy, VirtualDisk
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.provisioning import CandidatePair, VmSpec
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.provisioning.disks import ProvisioningDisks
from virtbyte_backend.services.provisioning.facts import PlacementFacts
from virtbyte_backend.services.provisioning.reservation import (
    MIB,
    Candidate,
    PlacementResources,
    ProvisioningReservation,
)
from virtbyte_contracts.agent import CAPABILITY_RETAINED_DISKS
from virtbyte_contracts.commands import MAX_SEED_BYTES

__all__ = ["PlacementPolicy", "PlacementRequest", "ProvisioningPlacement"]


@dataclass(frozen=True, slots=True)
class PlacementPolicy:
    """
    Host freshness thresholds and mandatory virtualization capability.
    """

    freshness: FreshnessPolicy
    require_kvm: bool


@dataclass(frozen=True, slots=True)
class PlacementRequest:
    """
    VM specification and the candidate placements for its admission.
    """

    new: VmSpec
    pairs: list[CandidatePair]
    operation: str


class ProvisioningPlacement:
    """
    Evaluates placement candidates and commits VM reservations under row locks.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        policy: PlacementPolicy,
        clock: Clock,
    ) -> None:
        """
        Initialise the placement coordinator.

        :param session: request database session.
        :param admission: project locks, quotas, idempotency, and task records.
        :param policy: required freshness and virtualization capabilities.
        :param clock: source of current time.
        """
        self._admission = admission
        self._storage = StorageRepository(session)
        self._nodes = NodeRepository(session)
        self._images = ImageRepository(session)
        self._ops = StorageOpsRepository(session)

        self._isos = IsoRepository(session)
        self.disks = ProvisioningDisks(self._storage, OwnershipRepository(session))
        self.facts = PlacementFacts(ManagedVmRepository(session), self._storage, policy.freshness, clock)
        self._reservation = ProvisioningReservation(session, admission, self.disks, clock)
        self._require_kvm = policy.require_kvm

    async def place(
        self,
        project_id: UUID,
        request: PlacementRequest,
        context: CreationContext,
    ) -> TaskAccepted:
        """
        Do the whole placement in one transaction under the needed locks.

        :param project_id: the project.
        :param request: requested VM specification and candidates.
        :param context: mutation identity and intended resource owner.
        :return: The accepted task, including its replay status.
        """
        new, pairs = request.new, request.pairs
        hw_error = hardware_sizing_refusal(new.vcpus, new.memory_mib, new.hardware)
        if hw_error is not None:
            raise InvalidRequestError(hw_error)

        digest = fingerprint(vm=new, pairs=[(p.storage_pool_id, p.network_id) for p in pairs])
        project = await self._admission.lock_project(project_id)

        task_request = TaskRequest(context, request.operation, digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        image = await self._image(project_id, new)
        iso = await self._iso(project_id, new.iso_image_id)
        policy = await self._storage_policy(new.storage_policy_id)

        candidates = await self._candidates(pairs)
        candidates = self._filter_candidates_for_policy(candidates, policy)
        await self._nodes.lock_many(sorted({node.id for node, _, _ in candidates}, key=str))
        total_disk_bytes = (new.disk_gib + sum(new.data_disk_gib)) * GIB
        await self._admission.require_quota(
            project,
            VmReservation(new.vcpus, new.memory_mib * MIB, total_disk_bytes),
            owner_user_id=context.owner_user_id,
        )

        attached = await self.disks.lock_and_validate_attachable_disks(project_id, list(new.attached_disk_ids))
        filtered = self._filter_candidates_for_attached(candidates, attached)
        fit, chosen = await self._choose(filtered, new, image, scheduled=len(pairs) > 1)
        task = await self._reservation.reserve(
            project_id,
            new,
            PlacementResources(image, iso, policy, chosen, attached),
            owner_user_id=context.owner_user_id,
        )

        where = {"node": fit.host.node_id, "pool": fit.pool.pool_id, "network": fit.network.network_id}
        self._admission.record(task, task_request, where, stage="placement_reserved")
        return TaskAccepted.of(task, replayed=False)

    @staticmethod
    def _filter_candidates_for_attached(candidates: list[Candidate], attached: list[VirtualDisk]) -> list[Candidate]:
        """
        Restrict placement candidates when reusing local retained disks.

        :param candidates: resolved candidates.
        :param attached: locked retained disks to attach.
        :raises PlacementRefusedError: if no candidate matches the disks' pool and capability.
        """
        if not attached:
            return candidates

        pool_id = attached[0].pool_id
        matching = [
            candidate
            for candidate in candidates
            if candidate[1].id == pool_id and CAPABILITY_RETAINED_DISKS in candidate[0].capabilities
        ]
        if not matching:
            raise PlacementRefusedError(
                "no candidate shares the attached disks' storage pool with retained-disk support"
            )

        return matching

    async def _choose(
        self, candidates: list[Candidate], new: VmSpec, image: ImageVersion | None, *, scheduled: bool
    ) -> tuple[Fit, Candidate]:
        """
        Judge every candidate and pick the best acceptable one.

        :param candidates: the candidates, resolved and with their nodes locked.
        :param new: the VM.
        :param image: its image, if any.
        :param scheduled: whether this is automatic placement.
        :raises PlacementRefusedError: if none is acceptable.
        """
        wanted = Wanted(
            name=new.name,
            vcpus=new.vcpus,
            memory_bytes=new.memory_mib * MIB,
            disk_bytes=_total_bytes(new),
            from_image=image is not None,
            cloud_init=new.cloud_init is not None,
            require_kvm=self._require_kvm,
        )
        fits: dict[tuple[UUID, UUID], Candidate] = {}
        verdicts: list[Fit] = []
        reasons: list[str] = []
        for node, pool, network in candidates:
            verdict = judge(
                await self.facts.host_facts(node),
                await self.facts.pool_facts(pool),
                NetworkFacts(network.id, network.active),
                wanted,
            )
            if isinstance(verdict, Fit):
                verdicts.append(verdict)
                fits[pool.id, network.id] = (node, pool, network)
                continue

            reasons.append(f"{node.name}: {verdict}")

        if not verdicts:
            prefix = "no acceptable candidate" if scheduled else "cannot place the VM"
            raise PlacementRefusedError(f"{prefix} ({'; '.join(reasons)})")

        chosen = best(verdicts)
        return chosen, fits[chosen.pool.pool_id, chosen.network.network_id]

    async def _image(self, project_id: UUID, new: VmSpec) -> ImageVersion | None:
        """
        Return the READY image the VM boots from, checking that the disk holds it.

        :param project_id: the project.
        :param new: the VM.
        :raises ImageUnavailableError: if the image does not qualify.
        :return: The READY image the VM boots from, checking that the disk holds it.
        """
        if new.image_version_id is None and new.cloud_init is not None:
            raise ImageUnavailableError("cloud-init needs an image that supports it")

        if new.image_version_id is None:
            return None

        image = await self._images.get(project_id, new.image_version_id)
        if image is None or image.state != ImageState.READY:
            raise ImageUnavailableError("the image is not a READY version of this project")

        if image.virtual_bytes is None or new.disk_gib * GIB < image.virtual_bytes:
            raise ImageUnavailableError("the disk is smaller than the image")

        return image

    async def _iso(self, project_id: UUID, iso_id: UUID | None) -> IsoImage | None:
        """
        Resolve and validate a READY project ISO library entry when specified.

        :param project_id: project UUID.
        :param iso_id: optional ISO UUID.
        :raises IsoNotFoundError: if the ISO does not exist in the project.
        :raises IsoStateError: if the ISO upload is not yet ``READY``.
        """
        if iso_id is None:
            return None

        iso = await self._isos.get_iso(project_id, iso_id, lock=True)
        if iso is None:
            raise IsoNotFoundError(str(iso_id))

        if iso.state != "READY":
            raise IsoStateError(iso.state)

        return iso

    async def _storage_policy(self, policy_id: UUID | None) -> StoragePolicy | None:
        """
        Fetch a storage policy by id if requested.

        :param policy_id: optional storage policy UUID.
        :raises StoragePolicyNotFoundError: if not found.
        :return: A storage policy by id if requested.
        """
        if policy_id is None:
            return None

        policy = await self._ops.get_policy(policy_id)
        if policy is None:
            raise StoragePolicyNotFoundError(str(policy_id))

        return policy

    @staticmethod
    def _filter_candidates_for_policy(candidates: list[Candidate], policy: StoragePolicy | None) -> list[Candidate]:
        """
        Ensure at least one placement candidate pool matches ``policy.pool_types``.

        :param candidates: resolved placement candidates.
        :param policy: optional storage policy.
        :raises StoragePolicyMismatchError: if no candidate pool satisfies the policy.
        """
        if policy is None:
            return candidates

        matching = [c for c in candidates if pool_matches_policy(c[1].type, list(policy.pool_types))]
        if not matching:
            raise StoragePolicyMismatchError(f"requires pool type in {list(policy.pool_types)}")

        return matching

    async def _candidates(self, pairs: list[CandidatePair]) -> list[Candidate]:
        """
        Resolve each pair to rows, requiring pool and network on one node.

        :param pairs: the candidate pairs.
        :raises PairInvalidError: if a pool or network is unknown or on different nodes.
        :return: Each pair to rows, requiring pool and network on one node.
        """
        candidates: list[Candidate] = []
        for pair in pairs:
            pool = await self._storage.pool(pair.storage_pool_id)
            network = await self._storage.network(pair.network_id)
            if pool is None or network is None:
                raise PairInvalidError("a pool and network must exist and share a node")

            node = await self._nodes.get(pool.node_id)
            if node is None or pool.node_id != network.node_id:
                raise PairInvalidError("a pool and network must exist and share a node")

            candidates.append((node, pool, network))

        return candidates


def _total_bytes(new: VmSpec) -> int:
    """
    Return everything the VM takes from its pool: root, data and seed media.

    :param new: the VM.
    :return: Everything the VM takes from its pool: root, data and seed media.
    """
    total = (new.disk_gib + sum(new.data_disk_gib)) * GIB
    return total + (MAX_SEED_BYTES if new.cloud_init else 0)
