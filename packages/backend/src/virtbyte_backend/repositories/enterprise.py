"""
Repositories for Slice 22 (LDAP/SAML providers, custom roles, object ACLs, audit export)
and Slice 27 (billing rates, usage metering, snapshot & backup space totals).
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.list_queries import DEFAULT_AUDIT_PAGE_SIZE
from virtbyte_backend.models import (
    BillingRate,
    ComputeEvent,
    CustomRole,
    IdentityEvent,
    IdentityProvider,
    ManagedVm,
    ManagementAudit,
    ObjectPermission,
    Project,
    UsageSample,
    VirtualDisk,
    VmBackup,
    VmSnapshot,
)

__all__ = ["EnterpriseRepository"]


class EnterpriseRepository:
    """
    Data access helpers for enterprise identity/RBAC, cross-table audit export and tenancy metering.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request-scoped SQLAlchemy session.
        """
        self._session = session

    async def list_providers(self) -> list[IdentityProvider]:
        """
        List configured AD/LDAP and SAML providers ordered by creation time.

        :return: The list of configured AD/LDAP and SAML providers ordered by creation time.
        """
        return list(await self._session.scalars(select(IdentityProvider).order_by(IdentityProvider.name)))

    async def get_provider(self, provider_id: UUID) -> IdentityProvider | None:
        """
        Return one identity provider by id, or ``None``.

        :param provider_id: provider UUID.
        :return: One identity provider by id, or ``None``.
        """
        return await self._session.get(IdentityProvider, provider_id)

    async def add_provider(self, provider: IdentityProvider) -> None:
        """
        Insert a new identity provider row.

        :param provider: ``IdentityProvider`` row.
        """
        self._session.add(provider)
        await self._session.flush()

    async def delete_provider(self, provider: IdentityProvider) -> None:
        """
        Delete an identity provider row.

        :param provider: row to remove.
        """
        await self._session.delete(provider)

    async def list_roles(self) -> list[CustomRole]:
        """
        List custom RBAC roles ordered by name.

        :return: The list of custom RBAC roles ordered by name.
        """
        return list(await self._session.scalars(select(CustomRole).order_by(CustomRole.name)))

    async def get_role(self, role_id: UUID) -> CustomRole | None:
        """
        Return one custom role by id, or ``None``.

        :param role_id: custom role UUID.
        :return: One custom role by id, or ``None``.
        """
        return await self._session.get(CustomRole, role_id)

    async def add_role(self, role: CustomRole) -> None:
        """
        Persist a new custom RBAC role.

        :param role: ``CustomRole`` row.
        """
        self._session.add(role)
        await self._session.flush()

    async def flush(self) -> None:
        """
        Flush pending ORM mutations to enforce database uniqueness constraints immediately.
        """
        await self._session.flush()

    async def delete_role(self, role: CustomRole) -> None:
        """
        Delete a custom RBAC role.

        :param role: row to remove.
        """
        await self._session.delete(role)

    async def list_object_permissions(
        self,
        project_id: UUID,
        *,
        resource_kind: str | None = None,
        resource_id: UUID | None = None,
    ) -> list[ObjectPermission]:
        """
        List per-object permissions in a project, optionally filtered by resource.

        :param project_id: project UUID.
        :param resource_kind: optional resource type filter.
        :param resource_id: optional resource UUID filter.
        :return: The list of per-object permissions in a project, optionally filtered by resource.
        """
        stmt = select(ObjectPermission).where(ObjectPermission.project_id == project_id)
        if resource_kind is not None:
            stmt = stmt.where(ObjectPermission.resource_kind == resource_kind)

        if resource_id is not None:
            stmt = stmt.where(ObjectPermission.resource_id == resource_id)

        return list(await self._session.scalars(stmt.order_by(ObjectPermission.created_at, ObjectPermission.id)))

    async def get_object_permission(self, permission_id: UUID) -> ObjectPermission | None:
        """
        Return one per-object permission assignment, or ``None``.

        :param permission_id: ACL entry UUID.
        :return: One per-object permission assignment, or ``None``.
        """
        return await self._session.get(ObjectPermission, permission_id)

    async def add_object_permission(self, entry: ObjectPermission) -> None:
        """
        Insert a per-object permission assignment row.

        :param entry: ``ObjectPermission`` row.
        """
        self._session.add(entry)
        await self._session.flush()

    async def delete_object_permission(self, entry: ObjectPermission) -> None:
        """
        Remove a per-object permission assignment row.

        :param entry: row to delete.
        """
        await self._session.delete(entry)

    async def compute_events_since(
        self, *, since: datetime | None, actor: str | None, project_id: UUID | None, limit: int
    ) -> list[ComputeEvent]:
        """
        Fetch compute audit events matching optional filters for audit export.

        :param since: optional lower timestamp bound.
        :param actor: optional exact actor match.
        :param project_id: optional project filter.
        :param limit: maximum rows to read.
        :return: Compute audit events matching optional filters for audit export.
        """
        stmt = select(ComputeEvent).order_by(ComputeEvent.recorded_at.desc()).limit(limit)
        if since is not None:
            stmt = stmt.where(ComputeEvent.recorded_at >= since)

        if actor is not None:
            stmt = stmt.where(ComputeEvent.actor == actor)

        if project_id is not None:
            stmt = stmt.where(ComputeEvent.project_id == project_id)

        return list(await self._session.scalars(stmt))

    async def identity_events_since(
        self, *, since: datetime | None, actor: str | None, project_id: UUID | None, limit: int
    ) -> list[IdentityEvent]:
        """
        Fetch identity audit events matching optional filters for audit export.

        :param since: optional lower timestamp bound.
        :param actor: optional exact actor match.
        :param project_id: optional project filter.
        :param limit: maximum rows to read.
        :return: Identity audit events matching optional filters for audit export.
        """
        stmt = select(IdentityEvent).order_by(IdentityEvent.recorded_at.desc()).limit(limit)
        if since is not None:
            stmt = stmt.where(IdentityEvent.recorded_at >= since)

        if actor is not None:
            stmt = stmt.where(IdentityEvent.actor == actor)

        if project_id is not None:
            stmt = stmt.where(IdentityEvent.project_id == project_id)

        return list(await self._session.scalars(stmt))

    async def management_audits_since(
        self, *, since: datetime | None, actor: str | None, limit: int
    ) -> list[ManagementAudit]:
        """
        Fetch cluster/node management audit events matching optional filters.

        :param since: optional lower timestamp bound.
        :param actor: optional exact actor match.
        :param limit: maximum rows to read.
        :return: Cluster/node management audit events matching optional filters.
        """
        stmt = select(ManagementAudit).order_by(ManagementAudit.recorded_at.desc()).limit(limit)
        if since is not None:
            stmt = stmt.where(ManagementAudit.recorded_at >= since)

        if actor is not None:
            stmt = stmt.where(ManagementAudit.actor == actor)

        return list(await self._session.scalars(stmt))

    async def get_rate(self, project_id: UUID | None) -> BillingRate | None:
        """
        Return the billing rate configured specifically for ``project_id``, or the global default.

        :param project_id: optional project UUID; pass ``None`` for platform default rate.
        :return: The billing rate configured specifically for ``project_id``, or the global default.
        """
        if project_id is not None:
            specific = await self._session.scalar(
                select(BillingRate).where(BillingRate.project_id == project_id).order_by(BillingRate.updated_at.desc())
            )
            if specific is not None:
                return specific

        return await self._session.scalar(
            select(BillingRate).where(BillingRate.project_id.is_(None)).order_by(BillingRate.updated_at.desc())
        )

    async def save_rate(self, rate: BillingRate) -> None:
        """
        Persist or flush a billing rate row.

        :param rate: ``BillingRate`` row.
        """
        self._session.add(rate)
        await self._session.flush()

    async def project_footprint(self, project_id: UUID) -> tuple[int, int, int, int, int, int]:
        """
        Measure current live VM count, vCPUs, memory, disk, estimated snapshot and backup bytes for a project.

        :param project_id: project UUID.
        """
        vm_stmt = select(
            func.count(ManagedVm.id),
            func.coalesce(func.sum(ManagedVm.vcpus), 0),
            func.coalesce(func.sum(ManagedVm.memory_bytes), 0),
        ).where(ManagedVm.project_id == project_id, ManagedVm.deleted_at.is_(None))
        vm_row = (await self._session.execute(vm_stmt)).one()

        storage_bytes = int(
            await self._session.scalar(
                select(func.coalesce(func.sum(VirtualDisk.capacity_bytes), 0)).where(
                    VirtualDisk.project_id == project_id, VirtualDisk.state != "RELEASED"
                )
            )
            or 0
        )

        # Estimate per-snapshot footprint using the snapshot's VM memory + base disk allocation proxy.
        snap_count = int(
            await self._session.scalar(
                select(func.count(VmSnapshot.id)).where(
                    VmSnapshot.project_id == project_id, VmSnapshot.state != "FAILED"
                )
            )
            or 0
        )
        # Each snapshot consumes memory allocation when live+memory plus a conservative copy-on-write slice.
        snap_mem_sum = 0
        snaps = list(
            await self._session.scalars(
                select(VmSnapshot).where(VmSnapshot.project_id == project_id, VmSnapshot.state != "FAILED")
            )
        )
        for snap in snaps:
            mem_mib = int(snap.config.get("memory_mib", 0)) if snap.include_memory else 0
            snap_mem_sum += (mem_mib << 20) + (512 << 20)

        snapshot_bytes = snap_mem_sum if snap_count > 0 else 0

        backup_bytes = await self.project_backup_bytes(project_id)
        return (
            int(vm_row[0] or 0),
            int(vm_row[1] or 0),
            int(vm_row[2] or 0),
            storage_bytes,
            snapshot_bytes,
            backup_bytes,
        )

    async def project_backup_bytes(self, project_id: UUID) -> int:
        """
        Sum the recorded backup bytes of a project, excluding failed backups.

        :param project_id: target project UUID.
        """
        statement = select(func.coalesce(func.sum(VmBackup.size_bytes), 0)).where(
            VmBackup.project_id == project_id, VmBackup.state != "FAILED"
        )
        return int(await self._session.scalar(statement) or 0)

    async def add_sample(self, sample: UsageSample) -> None:
        """
        Insert a point-in-time usage sample row.

        :param sample: ``UsageSample`` row.
        """
        self._session.add(sample)
        await self._session.flush()

    async def list_samples(
        self,
        project_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = DEFAULT_AUDIT_PAGE_SIZE,
    ) -> list[UsageSample]:
        """
        Return chronological usage samples for ``project_id``.

        :param project_id: project UUID.
        :param since: optional inclusive start timestamp.
        :param until: optional exclusive end timestamp.
        :param limit: max samples to return.
        :return: Chronological usage samples for ``project_id``.
        """
        stmt = select(UsageSample).where(UsageSample.project_id == project_id).order_by(UsageSample.sampled_at.desc())
        if since is not None:
            stmt = stmt.where(UsageSample.sampled_at >= since)

        if until is not None:
            stmt = stmt.where(UsageSample.sampled_at <= until)

        return list(reversed(list(await self._session.scalars(stmt.limit(limit)))))

    async def get_project(self, project_id: UUID) -> Project | None:
        """
        Fetch a project row by primary key.

        :param project_id: project UUID.
        :return: A project row by primary key.
        """
        return await self._session.get(Project, project_id)

    async def list_project_ids(self) -> list[UUID]:
        """
        Return all existing project UUIDs for background tenancy metering.

        :return: All existing project UUIDs for background tenancy metering.
        """
        return list(await self._session.scalars(select(Project.id)))
