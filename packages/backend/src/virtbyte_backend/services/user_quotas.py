"""
Service managing global and project-scoped user quotas and enforcement checks.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import UserQuotaLimits, UserResourceUsage, over_user_quota
from virtbyte_backend.domain.identity_inputs import OwnerScope
from virtbyte_backend.errors import ProjectNotFoundError, UserNotFoundError, UserQuotaExceededError
from virtbyte_backend.models import UserQuota
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.user_quotas import UserQuotaRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.user_quotas import (
    MyQuotasOverview,
    UserQuotaStatusView,
    UserQuotaUpsertRequest,
    UserQuotaUsageView,
)

__all__ = ["UserQuotaService", "enforce_user_quota"]


async def enforce_user_quota(
    repo: UserQuotaRepository,
    owner: OwnerScope,
    delta: UserResourceUsage,
    *,
    lock: bool = True,
) -> None:
    """
    Refuse resource allocation that would exceed ``user_id``'s global or project quota.

    :param repo: user quota repository over the request transaction.
    :param owner: resource owner and project context.
    :param delta: requested positive or negative resource deltas.
    :param lock: acquire row lock on the user row when mutating quota state.
    :raises UserQuotaExceededError: naming the exceeded user limit.
    """
    user_id, project_id = owner.user_id, owner.project_id
    deltas = (
        delta.vms,
        delta.vcpus,
        delta.memory_bytes,
        delta.disk_bytes,
        delta.snapshot_bytes,
        delta.backup_bytes,
    )
    if user_id is None or not any(d > 0 for d in deltas):
        return

    project_row = await repo.get_quota(user_id, project_id)
    global_row = await repo.get_quota(user_id, None)
    if project_row is None and global_row is None:
        return

    if lock:
        await repo.lock_user(user_id)

    for scope_project_id, row in ((project_id, project_row), (None, global_row)):
        if row is None:
            continue

        used = await repo.user_usage(user_id, project_id=scope_project_id)
        exceeded = over_user_quota(_limits(row), used, delta)
        if exceeded is not None:
            raise UserQuotaExceededError(exceeded)


class UserQuotaService:
    """
    Configures, inspects, and computes live usage for global and per-project user quotas.
    """

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        """
        Create the user quota service.

        :param session: request database session.
        :param clock: clock source.
        """
        self._quotas = UserQuotaRepository(session)
        self._users = UserRepository(session)
        self._projects = ProjectRepository(session)
        self._audit = AuditRepository(session)
        self._clock = clock

    async def get_my_quotas(self, user_id: UUID | None) -> MyQuotasOverview:
        """
        Return the caller's configured quotas and current global/project usage.

        :param user_id: signed-in user UUID, or ``None``.
        :return: The caller's configured quotas and current global/project usage.
        """
        if user_id is None:
            return MyQuotasOverview(user_id=None, global_used=UserQuotaUsageView.of(UserResourceUsage()))

        rows = await self._quotas.list_for_user(user_id)
        global_used = await self._quotas.user_usage(user_id, project_id=None)
        project_map = {p.id: p.name for p in await self._projects.page(member=None, after=None, limit=500)}
        user = await self._users.get(user_id)

        global_view: UserQuotaStatusView | None = None
        project_views: list[UserQuotaStatusView] = []
        for row in rows:
            if row.project_id is None:
                usage = global_used
            else:
                usage = await self._quotas.user_usage(user_id, project_id=row.project_id)

            view = UserQuotaStatusView.of(
                row,
                usage,
                user=user,
                project_name=project_map.get(row.project_id) if row.project_id else None,
            )
            if row.project_id is None:
                global_view = view
            else:
                project_views.append(view)

        return MyQuotasOverview(
            user_id=user_id,
            global_quota=global_view,
            project_quotas=project_views,
            global_used=UserQuotaUsageView.of(global_used),
        )

    async def list_user_quotas(self, user_id: UUID) -> list[UserQuotaStatusView]:
        """
        List all global and project-scoped quota entries for ``user_id``.

        :param user_id: target user UUID.
        :return: All global and project-scoped quota entries for ``user_id``.
        """
        user = await self._users.get(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        rows = await self._quotas.list_for_user(user_id)
        project_map = {p.id: p.name for p in await self._projects.page(member=None, after=None, limit=500)}
        views: list[UserQuotaStatusView] = []
        for row in rows:
            usage = await self._quotas.user_usage(user_id, project_id=row.project_id)
            views.append(
                UserQuotaStatusView.of(
                    row,
                    usage,
                    user=user,
                    project_name=project_map.get(row.project_id) if row.project_id else None,
                )
            )

        return views

    async def list_project_quotas(
        self, project_id: UUID, *, only_user_id: UUID | None = None
    ) -> list[UserQuotaStatusView]:
        """
        List per-user quota entries inside ``project_id``.

        :param project_id: target project UUID.
        :param only_user_id: optional user UUID filter for non-admin callers.
        :return: The list of per-user quota entries inside ``project_id``.
        """
        project = await self._projects.get(project_id)
        if project is None:
            raise ProjectNotFoundError(str(project_id))

        rows = await self._quotas.list_for_project(project_id)
        if only_user_id is not None:
            rows = [r for r in rows if r.user_id == only_user_id]

        users_by_id = {u.id: u for u in await self._users.all()}
        views: list[UserQuotaStatusView] = []
        for row in rows:
            user = users_by_id.get(row.user_id)
            usage = await self._quotas.user_usage(row.user_id, project_id=project_id)
            views.append(
                UserQuotaStatusView.of(
                    row,
                    usage,
                    user=user,
                    project_name=project.name,
                )
            )

        return views

    async def upsert_quota(
        self,
        user_id: UUID,
        project_id: UUID | None,
        body: UserQuotaUpsertRequest,
        *,
        actor: str,
    ) -> UserQuotaStatusView:
        """
        Create or update a user's global or project-scoped quota ceiling.

        :param user_id: target user UUID.
        :param project_id: optional project UUID; ``None`` configures the user's global quota.
        :param body: optional quota limits.
        :param actor: acting administrator label.
        """
        user = await self._quotas.lock_user(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))

        project_name: str | None = None
        if project_id is not None:
            project = await self._projects.get(project_id)
            if project is None:
                raise ProjectNotFoundError(str(project_id))

            project_name = project.name

        row = await self._quotas.get_quota(user_id, project_id)
        if row is None:
            row = UserQuota(user_id=user_id, project_id=project_id)
            _apply_fields(row, body)
            row.updated_at = self._clock()
            await self._quotas.add(row)
        else:
            _apply_fields(row, body)
            row.updated_at = self._clock()

        usage = await self._quotas.user_usage(user_id, project_id=project_id)
        self._audit.identity_event(actor=actor, action="user.quota.upsert", user_id=user_id, project_id=project_id)
        return UserQuotaStatusView.of(row, usage, user=user, project_name=project_name)

    async def delete_quota(self, user_id: UUID, project_id: UUID | None, *, actor: str) -> None:
        """
        Remove a configured global or per-project quota row for ``user_id``.

        :param user_id: target user UUID.
        :param project_id: optional project UUID; ``None`` removes the global quota.
        :param actor: acting administrator label.
        """
        row = await self._quotas.get_quota(user_id, project_id)
        if row is None:
            return

        await self._quotas.delete(row)
        self._audit.identity_event(actor=actor, action="user.quota.delete", user_id=user_id, project_id=project_id)


def _limits(row: UserQuota) -> UserQuotaLimits:
    """
    Convert a ``UserQuota`` row into immutable ``UserQuotaLimits``.

    :param row: user quota ORM row.
    """
    return UserQuotaLimits(
        max_vms=row.max_vms,
        max_vcpus=row.max_vcpus,
        max_memory_bytes=row.max_memory_bytes,
        max_disk_bytes=row.max_disk_bytes,
        max_snapshot_bytes=row.max_snapshot_bytes,
        max_backup_bytes=row.max_backup_bytes,
    )


def _apply_fields(row: UserQuota, body: UserQuotaUpsertRequest) -> None:
    """
    Apply submitted quota limits onto a ``UserQuota`` ORM row.

    :param row: target ORM row.
    :param body: validated request payload.
    """
    row.max_vms = body.max_vms
    row.max_vcpus = body.max_vcpus
    row.max_memory_bytes = body.max_memory_bytes

    row.max_disk_bytes = body.max_disk_bytes
    row.max_snapshot_bytes = body.max_snapshot_bytes
    row.max_backup_bytes = body.max_backup_bytes
