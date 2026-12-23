"""
Live VM migration validation, agent preparation, and task queueing coordinator.
"""

from dataclasses import dataclass
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import NodeUnavailableError, PlacementRefusedError
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import ManagedVm, MigrationOperation, Node
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.resilience import LiveMigrateRequest, MigrationOperationView
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import require_live
from virtbyte_contracts.agent import CAPABILITY_LIVE_MIGRATION
from virtbyte_contracts.commands import CommandKind, LiveMigrateSpec
from virtbyte_contracts.resilience import MigrationPrepareSpec

__all__ = ["LiveMigrationCoordinator"]


@dataclass(frozen=True, slots=True)
class MigrationRoute:
    """
    Source and destination host of a validated live migration.
    """

    source: Node
    target: Node


class LiveMigrationCoordinator:
    """
    Validates prerequisites, prepares destination hosts, and queues live VM migrations.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agents: AgentClient | None,
        repo: ResilienceRepository,
    ) -> None:
        """
        Initialise the live migration coordinator.

        :param session: request database session.
        :param admission: shared VM lock, node freshness and task queue helper.
        :param agents: optional mTLS agent client.
        :param repo: resilience repository.
        """
        self._session = session
        self._admission = admission
        self._agents = agents
        self._repo = repo

    async def start_live_migration(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: LiveMigrateRequest,
        *,
        context: OperationContext,
    ) -> MigrationOperationView:
        """
        Validate prerequisites, prepare destination host agent, and queue live VM migration.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param body: migration destination and tuning parameters.
        :param context: actor, request correlation ID, and idempotency key.
        """
        digest = fingerprint(op="vm.live_migrate", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.live_migrate", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            existing = await self._repo.get_migration_by_task(known.id)
            if existing is not None:
                return MigrationOperationView.model_validate(existing)

        source_node, target_node, shared_ok, target_uri = await self._validate_live_migration(vm, body)
        spec = LiveMigrateSpec(
            target_node_id=target_node.id,
            target_endpoint=target_node.endpoint,
            target_uri=target_uri,
            target_pin_sha256_hex=target_node.certificate_sha256.hex(),
            bandwidth_mbps=body.bandwidth_mbps,
            max_downtime_ms=body.max_downtime_ms,
            post_copy=body.post_copy,
            auto_converge=body.auto_converge,
            encrypted=body.encrypted,
            shared_storage_verified=shared_ok,
            dry_run=body.dry_run,
        )

        task = await self._admission.queue(vm, source_node, TaskIntent(CommandKind.LIVE_MIGRATE, spec))
        op = self._repo.add_migration(
            MigrationOperation(
                vm_id=vm.id,
                project_id=vm.project_id,
                source_node_id=source_node.id,
                target_node_id=target_node.id,
                task_id=task.id,
                mode="live",
                state="transferring" if not body.dry_run else "planned",
                bandwidth_mbps=body.bandwidth_mbps,
                max_downtime_ms=body.max_downtime_ms,
                post_copy=body.post_copy,
                auto_converge=body.auto_converge,
                encrypted=body.encrypted,
                shared_storage_verified=shared_ok,
            )
        )
        self._admission.record(task, task_request, {"target_node_id": str(target_node.id), "dry_run": body.dry_run})
        await self._session.flush()
        return MigrationOperationView.model_validate(op)

    async def list_migrations(self, project_id: UUID, vm_id: UUID) -> list[MigrationOperationView]:
        """
        List recent migration records for one VM.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :return: The list of recent migration records for one VM.
        """
        rows = await self._repo.list_migrations_for_vm(project_id, vm_id)
        return [MigrationOperationView.model_validate(item) for item in rows]

    async def _validate_live_migration(self, vm: ManagedVm, body: LiveMigrateRequest) -> tuple[Node, Node, bool, str]:
        """
        Check VM live state, source/target node capabilities, FT lock and shared storage readiness.

        :param vm: locked managed VM.
        :param body: live migration parameters.
        """
        require_live(vm)
        require_current(vm, body.expected_generation)
        if body.target_node_id == vm.node_id:
            raise PlacementRefusedError("target_node_id must differ from the VM's current node")

        ft_pair = await self._repo.get_ft_pair_for_vm(vm.id)
        has_active_ft = ft_pair is not None and ft_pair.state in ("syncing", "protected")
        if has_active_ft:
            raise PlacementRefusedError("disable fault tolerance before migrating this VM")

        source_node = await self._admission.ready_node(vm.node_id, CommandKind.LIVE_MIGRATE, CAPABILITY_LIVE_MIGRATION)
        target_node = await self._admission.ready_node(
            body.target_node_id, CommandKind.LIVE_MIGRATE, CAPABILITY_LIVE_MIGRATION
        )
        if target_node.maintenance:
            raise PlacementRefusedError("destination node is in maintenance mode")

        state = await self._admission.guest_state(vm)
        if state not in ("running", "paused"):
            raise PlacementRefusedError(f"live migration requires running or paused VM (observed {state or 'unknown'})")

        required_pools, all_shared = await self._repo.vm_disk_pool_uuids(vm.id, target_node.id)
        if body.require_shared_storage and not all_shared:
            raise PlacementRefusedError("shared storage pool required on target node before live migration")

        target_uri = await self._prepare_destination(vm, MigrationRoute(source_node, target_node), body, required_pools)
        return source_node, target_node, all_shared, target_uri

    async def _prepare_destination(
        self,
        vm: ManagedVm,
        route: MigrationRoute,
        body: LiveMigrateRequest,
        required_pools: list[UUID],
    ) -> str:
        """
        Ask the destination agent to confirm migration readiness and return its target URI.

        :param vm: managed VM.
        :param route: source and destination hosts.
        :param body: migration parameters.
        :param required_pools: shared storage pool UUIDs needed on the target.
        """
        source_node, target_node = route.source, route.target
        if self._agents is None:
            return target_node.endpoint

        try:
            prep = await self._agents.prepare_migration(
                target_node.endpoint,
                pin=target_node.certificate_sha256,
                spec=MigrationPrepareSpec(
                    vm_id=vm.id,
                    libvirt_uuid=vm.libvirt_uuid,
                    vm_name=vm.name,
                    source_node_id=source_node.id,
                    source_endpoint=source_node.endpoint,
                    required_pool_uuids=required_pools if body.require_shared_storage else [],
                    bandwidth_mbps=body.bandwidth_mbps,
                    max_downtime_ms=body.max_downtime_ms,
                    encrypted=body.encrypted,
                ),
            )
        except AgentError as error:
            raise NodeUnavailableError(f"destination migration prepare failed: {error}") from error

        if not prep.ready:
            raise PlacementRefusedError(prep.message or "destination node rejected migration readiness")

        return _resolve_target_uri(prep.target_uri, target_node.endpoint, encrypted=body.encrypted)


def _resolve_target_uri(reported_uri: str, endpoint: str, *, encrypted: bool) -> str:
    """
    Ensure the destination libvirt URI carries a remote hostname for peer-to-peer migration.

    :param reported_uri: URI returned by the target agent's ``prepare_migration``.
    :param endpoint: destination agent HTTPS endpoint.
    :param encrypted: whether TLS transport is requested.
    """
    if urlparse(reported_uri).hostname:
        return reported_uri

    host = urlparse(endpoint).hostname
    if not host:
        return reported_uri

    transport = "tls" if encrypted else "tcp"
    return f"qemu+{transport}://{host}/system"
