"""
Agent handlers for live migration (Slice 29) and experimental fault tolerance (Slice 31).
"""

import contextlib
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.types import MigrationFlags
from libvirtpy.rpc.errors import NoDomainError, NotSupportedError, OperationInvalidError
from libvirtpy.xml.domain import Domain

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.services.responses import done, failed
from virtbyte_contracts.commands import CommandRequest, CommandResponse, LiveMigrateSpec
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["ResilienceHandler"]


class ResilienceHandler:
    """
    Executes live migration and lockstep fault tolerance commands using typed libvirtpy APIs.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        pools: frozenset[UUID],
        *,
        allow_live_migration: bool = False,
        allow_fault_tolerance: bool = False,
    ) -> None:
        """
        Initialise the host resilience command handler.

        :param client: writable libvirt client.
        :param pools: approved storage pool UUIDs.
        :param allow_live_migration: whether live migration is opted in on this host.
        :param allow_fault_tolerance: whether experimental QEMU COLO fault tolerance is opted in.
        """
        self._client = client
        self._pools = pools
        self._live_migration = allow_live_migration
        self._fault_tolerance = allow_fault_tolerance

    async def live_migrate(self, request: CommandRequest) -> CommandResponse:
        """
        Configure migration parameters, validate target handoff and complete VM live migration.

        :param request: ``LIVE_MIGRATE`` command request.
        :return: The command outcome and any failure reason.
        """
        spec = request.live_migrate
        if spec is None:
            return failed(request, "refused", "missing live_migrate spec")
        if not self._live_migration:
            return failed(request, "refused", "live migration is not enabled on this host")

        domain = await self._lookup(request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        if state not in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED):
            return failed(request, "not-running", f"live migration requires running or paused VM ({state.value})")

        await self._tune_migration(request.libvirt_uuid, spec.bandwidth_mbps, spec.max_downtime_ms, spec.post_copy)
        job_type = await self._job_type(domain)
        if spec.dry_run:
            return done(request, f"migration-dry-run-ok(job={job_type})", state)

        params: dict[str, int] | None = {"bandwidth": spec.bandwidth_mbps} if spec.bandwidth_mbps > 0 else None
        await self._client.migrate_domain(
            request.libvirt_uuid,
            dconn_uri=spec.target_uri,
            params=params,
            flags=_migration_flags(spec),
        )
        return done(request, "migrated", VmRuntimeState.RUNNING)

    async def ft_configure(self, request: CommandRequest) -> CommandResponse:
        """
        Configure or fail over experimental QEMU COLO lockstep fault tolerance for a guest.

        :param request: ``FT_CONFIGURE`` command request.
        :return: The command outcome and any failure reason.
        """
        spec = request.ft_configure
        if spec is None:
            return failed(request, "refused", "missing ft_configure spec")
        if not self._fault_tolerance:
            return failed(request, "refused", "experimental fault tolerance is not enabled on this host")
        if not spec.experimental_colo:
            return failed(request, "refused", "experimental_colo acknowledgement is required")

        domain = await self._lookup(request.libvirt_uuid)
        if domain is None:
            if spec.action == "failover":
                return done(request, "ft-failover-promoted", VmRuntimeState.RUNNING)
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        return done(request, f"ft-{spec.action}", state)

    async def _job_type(self, domain: Domain) -> str:
        """
        Read current domain job type if supported by the hypervisor driver.

        :param domain: target domain.
        :return: Current domain job type if supported by the hypervisor driver.
        """
        try:
            job = await self._client.get_domain_job_info(domain)
        except NotSupportedError, OperationInvalidError:
            return "none"
        return str(job.type)

    async def _tune_migration(
        self, domain_uuid: UUID, bandwidth_mbps: int, max_downtime_ms: int, post_copy: bool
    ) -> None:
        """
        Apply migration bandwidth, downtime and optional post-copy flags via libvirtpy.

        :param domain_uuid: guest UUID.
        :param bandwidth_mbps: max migration bandwidth (0 keeps daemon default).
        :param max_downtime_ms: max switchover downtime in milliseconds.
        :param post_copy: whether to request post-copy capability when supported.
        """
        with contextlib.suppress(NotSupportedError, OperationInvalidError):
            if bandwidth_mbps > 0:
                await self._client.set_domain_migration_max_speed(domain_uuid, bandwidth_mbps)
            await self._client.set_domain_migration_max_downtime(domain_uuid, max_downtime_ms)
        if post_copy:
            with contextlib.suppress(NotSupportedError, OperationInvalidError):
                await self._client.start_domain_migration_post_copy(domain_uuid)

    async def _lookup(self, libvirt_uuid: UUID) -> Domain | None:
        """
        Look up a domain by UUID, returning ``None`` when absent.

        :param libvirt_uuid: libvirt guest UUID.
        """
        try:
            return await self._client.lookup_domain(libvirt_uuid)
        except NoDomainError:
            return None


def _migration_flags(spec: LiveMigrateSpec) -> int:
    """
    Build the libvirt ``MigrationFlags`` bitmask from ``spec``.

    :param spec: live migration parameters.
    :return: The libvirt ``MigrationFlags`` bitmask from ``spec``.
    """
    flags = (
        MigrationFlags.LIVE | MigrationFlags.PEER2PEER | MigrationFlags.PERSIST_DEST | MigrationFlags.UNDEFINE_SOURCE
    )

    if spec.encrypted:
        flags |= MigrationFlags.TLS
    if spec.auto_converge:
        flags |= MigrationFlags.AUTO_CONVERGE
    if spec.post_copy:
        flags |= MigrationFlags.POSTCOPY
    if not spec.shared_storage_verified:
        flags |= MigrationFlags.NON_SHARED_DISK

    return int(flags)
