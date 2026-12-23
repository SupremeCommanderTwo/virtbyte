"""
Tenancy metering, billing rates, showback statements, and snapshot/backup space quotas.
"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.enterprise import BillingRates, BillingWindow, UsagePoint, compute_showback
from virtbyte_backend.errors import ProjectNotFoundError
from virtbyte_backend.models import BillingRate, Project, UsageSample
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.schemas.enterprise import (
    BillingRateUpdate,
    BillingRateView,
    ProjectQuotasUpdate,
    ShowbackView,
    TenancyOverview,
    UsageSampleView,
)
from virtbyte_backend.schemas.projects import ProjectView
from virtbyte_backend.services.admission import Admission

__all__ = ["TenancyService"]


class TenancyService:
    """
    Usage metering, billing rates, showback statements and snapshot/backup space quotas.
    """

    def __init__(self, session: AsyncSession, admission: Admission, clock: Clock) -> None:
        """
        Initialise the tenancy metering service.

        :param session: request database session.
        :param admission: project locking helpers.
        :param clock: current UTC clock.
        """
        self._enterprise = EnterpriseRepository(session)
        self._audit = AuditRepository(session)
        self._admission = admission
        self._clock = clock

    async def sample_usage(self, project_id: UUID) -> TenancyOverview:
        """
        Measure a project's live footprint, record a ``UsageSample``, and return tenancy status.

        :param project_id: project UUID.
        """
        project = await self._require_project(project_id)
        vms, vcpus, mem_bytes, storage_bytes, snap_bytes, backup_bytes = await self._enterprise.project_footprint(
            project_id
        )
        sample = UsageSample(
            project_id=project_id,
            sampled_at=self._clock(),
            vm_count=vms,
            running_vcpus=vcpus,
            memory_bytes=mem_bytes,
            storage_bytes=storage_bytes,
            snapshot_bytes=snap_bytes,
            backup_bytes=backup_bytes,
        )
        await self._enterprise.add_sample(sample)
        return await self._build_overview(project, (vms, vcpus, mem_bytes, storage_bytes, snap_bytes, backup_bytes))

    async def get_overview(self, project_id: UUID) -> TenancyOverview:
        """
        Return current project usage, snapshot/backup space quotas and stored metering samples.

        :param project_id: project UUID.
        :return: Current project usage, snapshot/backup space quotas and stored metering samples.
        """
        project = await self._require_project(project_id)
        footprint = await self._enterprise.project_footprint(project_id)
        return await self._build_overview(project, footprint)

    async def update_quotas(self, project_id: UUID, body: ProjectQuotasUpdate, *, actor: str) -> ProjectView:
        """
        Update compute and snapshot/backup space quotas on a project.

        :param project_id: project UUID.
        :param body: optional quota overrides.
        :param actor: acting platform admin label.
        """
        project = await self._admission.lock_project(project_id)
        if body.max_vms is not None:
            project.max_vms = body.max_vms

        if body.max_vcpus is not None:
            project.max_vcpus = body.max_vcpus

        if body.max_memory_bytes is not None:
            project.max_memory_bytes = body.max_memory_bytes

        if body.max_snapshot_bytes is not None:
            project.max_snapshot_bytes = body.max_snapshot_bytes

        if body.max_backup_bytes is not None:
            project.max_backup_bytes = body.max_backup_bytes

        self._audit.identity_event(actor=actor, action="project.quotas.update", project_id=project_id)
        return ProjectView.model_validate(project)

    async def get_rate(self, project_id: UUID | None = None) -> BillingRateView:
        """
        Return the active billing rate for a project, or platform default values when unset.

        :param project_id: optional project UUID.
        :return: The active billing rate for a project, or platform default values when unset.
        """
        rate = await self._enterprise.get_rate(project_id)
        if rate is not None:
            return BillingRateView.of(rate)

        now = self._clock()
        default = BillingRate(
            project_id=project_id,
            currency="USD",
            vcpu_hour_cents=2,
            memory_gib_hour_cents=1,
            storage_gib_hour_cents=1,
            backup_gib_hour_cents=1,
            updated_at=now,
        )
        await self._enterprise.save_rate(default)
        return BillingRateView.of(default)

    async def set_rate(self, body: BillingRateUpdate, *, actor: str) -> BillingRateView:
        """
        Create or update unit showback billing rates globally or per project.

        :param body: unit price configuration.
        :param actor: acting platform admin label.
        """
        rate = BillingRate(
            project_id=body.project_id,
            currency=body.currency.upper(),
            vcpu_hour_cents=body.vcpu_hour_cents,
            memory_gib_hour_cents=body.memory_gib_hour_cents,
            storage_gib_hour_cents=body.storage_gib_hour_cents,
            backup_gib_hour_cents=body.backup_gib_hour_cents,
            updated_at=self._clock(),
        )
        await self._enterprise.save_rate(rate)
        self._audit.identity_event(actor=actor, action="tenancy.rates.update", project_id=body.project_id)
        return BillingRateView.of(rate)

    async def showback(
        self,
        project_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> ShowbackView:
        """
        Compute showback/chargeback statement for ``project_id`` over a requested UTC window.

        :param project_id: project UUID.
        :param since: window start UTC timestamp (defaults to 24h ago).
        :param until: window end UTC timestamp (defaults to now).
        :return: Showback/chargeback statement for ``project_id`` over a requested UTC window.
        """
        await self._require_project(project_id)

        end = until or self._clock()
        start = since or (end - timedelta(hours=24))
        rate = await self.get_rate(project_id)

        rows = await self._enterprise.list_samples(project_id, since=start, until=end, limit=500)
        points = [
            UsagePoint(
                sampled_at=row.sampled_at,
                running_vcpus=row.running_vcpus,
                memory_bytes=row.memory_bytes,
                storage_bytes=row.storage_bytes,
                backup_bytes=row.backup_bytes,
            )
            for row in rows
        ]

        report = compute_showback(
            project_id,
            points,
            BillingWindow(start, end),
            BillingRates(
                rate.currency,
                rate.vcpu_hour_cents,
                rate.memory_gib_hour_cents,
                rate.storage_gib_hour_cents,
                rate.backup_gib_hour_cents,
            ),
        )
        return ShowbackView.of(report)

    async def meter_all_projects(self) -> int:
        """
        Capture a usage metering sample for every existing project.

        :return: count of sampled projects.
        """
        project_ids = await self._enterprise.list_project_ids()
        for project_id in project_ids:
            await self.sample_usage(project_id)

        return len(project_ids)

    async def _require_project(self, project_id: UUID) -> Project:
        """
        Load a project row or raise ``ProjectNotFoundError``.

        :param project_id: project UUID.
        :return: A project row or raise ``ProjectNotFoundError``.
        """
        project = await self._enterprise.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(str(project_id))

        return project

    async def _build_overview(
        self, project: Project, footprint: tuple[int, int, int, int, int, int]
    ) -> TenancyOverview:
        """
        Assemble a ``TenancyOverview`` schema from a project row and its measured footprint.

        :param project: project ORM row.
        :param footprint: tuple of ``(vms, vcpus, mem_bytes, storage_bytes, snap_bytes, backup_bytes)``.
        """
        vms, vcpus, mem_bytes, storage_bytes, snap_bytes, backup_bytes = footprint
        samples = await self._enterprise.list_samples(project.id, limit=100)
        return TenancyOverview(
            project_id=project.id,
            vm_count=vms,
            running_vcpus=vcpus,
            memory_bytes=mem_bytes,
            storage_bytes=storage_bytes,
            snapshot_used_bytes=snap_bytes,
            snapshot_quota_bytes=project.max_snapshot_bytes,
            backup_used_bytes=backup_bytes,
            backup_quota_bytes=project.max_backup_bytes,
            samples=[UsageSampleView.of(s) for s in samples],
        )
