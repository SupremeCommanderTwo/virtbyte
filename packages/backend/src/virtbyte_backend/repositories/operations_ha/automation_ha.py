"""
Scheduled automation tasks, resource profiles, API tokens, and control-plane HA lease queries.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operations_ha import DEFAULT_REPLICA_VERSION, DEFAULT_SCHEDULED_TASK_LIMIT
from virtbyte_backend.models import ApiToken, BackendReplica, HaLease, ResourceProfile, ScheduledTask

__all__ = ["AutomationHaStore"]


class AutomationHaStore:
    """
    Database queries and mutations for automation schedules, profiles, API tokens, and HA state.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind a SQLAlchemy session.

        :param session: request-scoped SQLAlchemy session.
        """
        self._session = session

    async def list_scheduled_tasks(self, project_id: UUID) -> list[ScheduledTask]:
        """
        List scheduled automation tasks belonging to ``project_id``.

        :param project_id: project UUID.
        :return: The list of scheduled automation tasks belonging to ``project_id``.
        """
        stmt = (
            select(ScheduledTask)
            .where(ScheduledTask.project_id == project_id)
            .order_by(ScheduledTask.created_at.desc(), ScheduledTask.id.desc())
        )
        return list(await self._session.scalars(stmt))

    async def due_scheduled_tasks(
        self, now: datetime, *, limit: int = DEFAULT_SCHEDULED_TASK_LIMIT
    ) -> list[ScheduledTask]:
        """
        Lock enabled scheduled tasks whose ``next_run_at <= now``.

        :param now: current UTC timestamp.
        :param limit: max batch size.
        """
        stmt = (
            select(ScheduledTask)
            .where(ScheduledTask.enabled.is_(True), ScheduledTask.next_run_at <= now)
            .order_by(ScheduledTask.next_run_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(await self._session.scalars(stmt))

    async def get_scheduled_task(self, project_id: UUID, schedule_id: UUID) -> ScheduledTask | None:
        """
        Fetch one scheduled automation task inside a project.

        :param project_id: project UUID.
        :param schedule_id: schedule UUID.
        :return: One scheduled automation task inside a project.
        """
        stmt = select(ScheduledTask).where(ScheduledTask.project_id == project_id, ScheduledTask.id == schedule_id)
        return await self._session.scalar(stmt)

    async def add_scheduled_task(self, task: ScheduledTask) -> None:
        """
        Insert a scheduled automation task.

        :param task: ``ScheduledTask`` row.
        """
        self._session.add(task)
        await self._session.flush()

    async def delete_scheduled_task(self, task: ScheduledTask) -> None:
        """
        Delete a scheduled automation task.

        :param task: row to delete.
        """
        await self._session.delete(task)

    async def list_profiles(self, *, kind: str | None = None) -> list[ResourceProfile]:
        """
        List VM or host profiles ordered by name.

        :param kind: optional ``vm`` or ``host`` filter.
        :return: The list of vM or host profiles ordered by name.
        """
        stmt = select(ResourceProfile).order_by(ResourceProfile.name)
        if kind is not None:
            stmt = stmt.where(ResourceProfile.kind == kind)

        return list(await self._session.scalars(stmt))

    async def get_profile(self, profile_id: UUID) -> ResourceProfile | None:
        """
        Fetch one resource profile by primary key.

        :param profile_id: profile UUID.
        :return: One resource profile by primary key.
        """
        return await self._session.get(ResourceProfile, profile_id)

    async def add_profile(self, profile: ResourceProfile) -> None:
        """
        Insert a new resource profile.

        :param profile: ``ResourceProfile`` row.
        """
        self._session.add(profile)
        await self._session.flush()

    async def delete_profile(self, profile: ResourceProfile) -> None:
        """
        Delete a resource profile.

        :param profile: row to delete.
        """
        await self._session.delete(profile)

    async def list_api_tokens(self) -> list[ApiToken]:
        """
        List all API tokens ordered by creation date, newest first.

        :return: All API tokens ordered by creation date, newest first.
        """
        return list(await self._session.scalars(select(ApiToken).order_by(ApiToken.created_at.desc())))

    async def get_api_token(self, token_id: UUID) -> ApiToken | None:
        """
        Fetch an API token by primary key.

        :param token_id: token UUID.
        :return: An API token by primary key.
        """
        return await self._session.get(ApiToken, token_id)

    async def get_api_token_by_hash(self, token_hash: bytes) -> ApiToken | None:
        """
        Look up an API token by SHA-256 hash.

        :param token_hash: 32-byte SHA-256 digest.
        """
        return await self._session.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))

    async def add_api_token(self, token: ApiToken) -> None:
        """
        Persist an API token row.

        :param token: ``ApiToken`` row.
        """
        self._session.add(token)
        await self._session.flush()

    async def delete_api_token(self, token: ApiToken) -> None:
        """
        Delete an API token row.

        :param token: row to delete.
        """
        await self._session.delete(token)

    async def acquire_or_renew_lease(self, role: str, backend_id: UUID, now: datetime, expires_at: datetime) -> HaLease:
        """
        Atomically acquire an expired/absent HA lease or renew an active lease already held by ``backend_id``.

        :param role: leader election role name (for example ``collector`` or ``task_engine``).
        :param backend_id: candidate backend replica UUID.
        :param now: current UTC timestamp.
        :param expires_at: new lease expiry UTC timestamp if acquired/renewed.
        """
        stmt = select(HaLease).where(HaLease.role == role).with_for_update()
        lease = await self._session.scalar(stmt)
        if lease is None:
            await self._session.execute(
                insert(HaLease)
                .values(role=role, leader_id=backend_id, acquired_at=now, expires_at=expires_at, heartbeat_count=1)
                .on_conflict_do_nothing(index_elements=["role"])
            )
            lease = await self._session.scalar(stmt)
            if lease is None:
                raise RuntimeError(f"HA lease for role {role!r} missing after upsert")

            if lease.leader_id == backend_id and lease.acquired_at == now:
                return lease

        if lease.leader_id == backend_id or lease.expires_at <= now:
            if lease.leader_id != backend_id:
                lease.leader_id = backend_id
                lease.acquired_at = now
                lease.heartbeat_count = 1
            else:
                lease.heartbeat_count += 1

            lease.expires_at = expires_at
            await self._session.flush()

        return lease

    async def step_down_lease(self, role: str, backend_id: UUID, now: datetime) -> HaLease | None:
        """
        Relinquish an active HA lease immediately so a standby replica can take over.

        :param role: role name.
        :param backend_id: current leader backend UUID.
        :param now: current UTC timestamp.
        """
        lease = await self._session.scalar(select(HaLease).where(HaLease.role == role).with_for_update())
        if lease is not None and lease.leader_id == backend_id:
            lease.expires_at = now
            await self._session.flush()

        return lease

    async def upsert_replica(
        self, backend_id: UUID, hostname: str, now: datetime, version: str = DEFAULT_REPLICA_VERSION
    ) -> BackendReplica:
        """
        Register or update heartbeat timestamp for a backend replica.

        :param backend_id: replica UUID.
        :param hostname: host name or container id.
        :param now: current UTC timestamp.
        :param version: build version string.
        """
        stmt = (
            insert(BackendReplica)
            .values(id=backend_id, hostname=hostname, version=version, started_at=now, last_heartbeat_at=now)
            .on_conflict_do_update(
                index_elements=["id"],
                set_={"hostname": hostname, "last_heartbeat_at": now},
            )
            .returning(BackendReplica)
        )
        return (await self._session.scalars(stmt, execution_options={"populate_existing": True})).one()

    async def list_ha_state(self) -> tuple[list[HaLease], list[BackendReplica]]:
        """
        Return all HA leader leases and registered backend replicas.

        :return: All HA leader leases and registered backend replicas.
        """
        leases = list(await self._session.scalars(select(HaLease).order_by(HaLease.role)))
        replicas = list(await self._session.scalars(select(BackendReplica).order_by(BackendReplica.started_at)))
        return leases, replicas
