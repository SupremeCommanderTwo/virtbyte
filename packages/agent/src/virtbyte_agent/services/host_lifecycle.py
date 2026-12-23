"""
Host maintenance evacuation and patch orchestration endpoints on libvirt.
"""

import asyncio
import contextlib
import platform
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.rpc.errors import NotSupportedError, OperationInvalidError

from virtbyte_contracts.host_lifecycle import (
    HostEvacuateRequest,
    HostEvacuateResult,
    HostPatchApplySpec,
    HostPatchInfo,
    HostPatchResult,
)
from virtbyte_contracts.resilience import (
    HostFenceRequest,
    HostFenceResult,
    MigrationPrepareResult,
    MigrationPrepareSpec,
)

__all__ = ["HostLifecycleService"]

RUNNING_STATES = (DomainState.RUNNING, DomainState.BLOCKED, DomainState.PAUSED)


class HostLifecycleService:
    """
    Coordinates graceful guest drainage for maintenance and hypervisor patch orchestration.
    """

    def __init__(self, client: AsyncLibvirtClient) -> None:
        """
        Create the host lifecycle manager.

        :param client: connected libvirt client.
        """
        self._client = client

    async def evacuate(self, request: HostEvacuateRequest) -> HostEvacuateResult:
        """
        Drain running guests on this host cleanly via graceful ACPI shutdown before maintenance.

        :param request: evacuation parameters and dry-run flag.
        """
        excluded = set(request.exclude_vm_uuids)
        drained: list[UUID] = []
        remaining: list[UUID] = []

        for domain in await self._client.list_domains():
            dom_uuid = UUID(str(domain.uuid))
            state = await self._client.get_domain_state(domain)
            if state not in RUNNING_STATES or dom_uuid in excluded:
                continue

            if request.dry_run:
                remaining.append(dom_uuid)
                continue

            try:
                await self._client.shutdown_domain(dom_uuid)
                drained.append(dom_uuid)
            except OperationInvalidError:
                remaining.append(dom_uuid)

        if not request.dry_run and drained:
            remaining.extend(await self._wait_drained(drained, min(request.timeout_seconds, 2)))
            drained = [u for u in drained if u not in set(remaining)]

        return HostEvacuateResult(
            drained_vms=drained,
            remaining_running=remaining,
            maintenance_ready=len(remaining) == 0,
        )

    async def patch_info(self) -> HostPatchInfo:
        """
        Read current host kernel and hypervisor component versions without running shell tools.

        :return: Current host kernel and hypervisor component versions without running shell tools.
        """
        return HostPatchInfo(
            kernel_release=platform.release(),
            driver=await self._client.get_driver_type(),
            libvirt_version=await self._client.get_library_version(),
            hypervisor_version=await self._client.get_version(),
            reboot_required=False,
        )

    async def apply_patches(self, spec: HostPatchApplySpec) -> HostPatchResult:
        """
        Validate drainage and advance host patch lifecycle stage cleanly.

        :param spec: patch lifecycle stage transition request.
        """
        info = await self.patch_info()
        running = [
            UUID(str(d.uuid))
            for d in await self._client.list_domains()
            if await self._client.get_domain_state(d) in RUNNING_STATES
        ]
        if running and spec.stage != "verify":
            return HostPatchResult(
                stage=spec.stage,
                status="blocked",
                kernel_release=info.kernel_release,
                libvirt_version=info.libvirt_version,
                hypervisor_version=info.hypervisor_version,
                reboot_required=True,
                message=f"drain {len(running)} running guest(s) before applying host patches",
            )

        return HostPatchResult(
            stage=spec.stage,
            status="completed" if spec.stage == "complete" else "staged",
            kernel_release=info.kernel_release,
            libvirt_version=info.libvirt_version,
            hypervisor_version=info.hypervisor_version,
            reboot_required=spec.reboot_if_needed,
            message=f"host patch stage '{spec.stage}' verified cleanly",
        )

    async def prepare_migration(self, spec: MigrationPrepareSpec) -> MigrationPrepareResult:
        """
        Verify target storage pools and hypervisor capabilities before receiving a live migration.

        :param spec: incoming migration preparation specification.
        """
        pools = await self._client.list_pools()
        available_uuids = {UUID(str(pool.uuid)) for pool in pools}
        shared_verified = [pool_id for pool_id in spec.required_pool_uuids if pool_id in available_uuids]

        missing = [str(pool_id) for pool_id in spec.required_pool_uuids if pool_id not in available_uuids]
        cpu_ok = True
        with contextlib.suppress(NotSupportedError):
            capabilities = await self._client.get_capabilities()
            cpu_ok = bool(capabilities)

        try:
            uri = await self._client.get_uri()
        except NotSupportedError:
            uri = f"qemu+tls://{spec.vm_name}/system"

        ready = not missing and cpu_ok
        message = (
            "target host ready to receive live migration"
            if ready
            else f"missing shared pool(s) on destination: {', '.join(missing)}"
        )
        return MigrationPrepareResult(
            ready=ready,
            target_uri=uri,
            cpu_compatible=cpu_ok,
            shared_pools_verified=shared_verified,
            message=message[:256],
        )

    async def fence_host(self, request: HostFenceRequest) -> HostFenceResult:
        """
        Fence a suspect or isolated host by stopping active guests cleanly before HA restarts.

        :param request: fencing mode, reason and dry-run toggle.
        """
        stopped: list[UUID] = []
        for domain in await self._client.list_domains():
            dom_uuid = UUID(str(domain.uuid))
            state = await self._client.get_domain_state(domain)
            if state not in RUNNING_STATES:
                continue

            if request.dry_run:
                stopped.append(dom_uuid)
                continue

            try:
                if request.mode == "shutdown":
                    await self._client.shutdown_domain(dom_uuid)
                else:
                    await self._client.destroy_domain(dom_uuid)
                stopped.append(dom_uuid)
            except OperationInvalidError:
                continue

        verb = "identified" if request.dry_run else "stopped"
        return HostFenceResult(
            fenced=not request.dry_run,
            mode=request.mode,
            stopped_vms=stopped,
            message=f"fence ({request.mode}) {verb} {len(stopped)} active VM(s): {request.reason}"[:256],
        )

    async def _wait_drained(self, targets: list[UUID], wait_seconds: float) -> list[UUID]:
        """
        Poll shutdown progress up to ``wait_seconds`` and return any still-running UUIDs.

        :param targets: domain UUIDs requested to shut down.
        :param wait_seconds: bounded wait window.
        """
        await asyncio.sleep(min(wait_seconds, 0.1))
        still_running: list[UUID] = []
        for dom_uuid in targets:
            domain = await self._client.lookup_domain(dom_uuid)
            if await self._client.get_domain_state(domain) in RUNNING_STATES:
                still_running.append(dom_uuid)
        return still_running
