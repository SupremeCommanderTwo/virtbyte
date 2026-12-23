"""
Automation schedules, reusable profiles, and programmatic Bearer API tokens.
"""

from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.backups import InvalidCronError, next_cron_run
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operations_ha import TOKEN_PREFIX, generate_api_token, hash_api_token
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.errors import DuplicateError, InvalidRequestError, ProjectNotFoundError
from virtbyte_backend.models import ApiToken, ResourceProfile, ScheduledTask
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.operations_ha import OperationsHaRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.operations_ha import (
    ApiTokenCreate,
    ApiTokenCreatedView,
    ApiTokenView,
    ResourceProfileCreate,
    ResourceProfileView,
    ScheduledTaskCreate,
    ScheduledTaskRunResult,
    ScheduledTaskView,
)
from virtbyte_backend.services.identity.profiles import build_principal
from virtbyte_backend.services.operations_ha.scheduler import (
    ProjectMeterDispatcher,
    ScheduleDispatchers,
    VmBackupDispatcher,
    VmPowerDispatcher,
    VmSnapshotDispatcher,
    dispatch_due_schedule,
)

__all__ = [
    "AutomationService",
    "ProjectMeterDispatcher",
    "VmBackupDispatcher",
    "VmPowerDispatcher",
    "VmSnapshotDispatcher",
]


class AutomationService:
    """
    Recurring scheduled tasks, reusable VM/host profiles and programmatic Bearer API tokens.
    """

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        """
        Initialise the automation service.

        :param session: request database session.
        :param clock: current UTC clock.
        """
        self._ops = OperationsHaRepository(session)
        self._enterprise = EnterpriseRepository(session)
        self._users = UserRepository(session)

        self._vms = ManagedVmRepository(session)
        self._audit = AuditRepository(session)
        self._clock = clock

    async def list_schedules(self, project_id: UUID) -> list[ScheduledTaskView]:
        """
        List recurring automation schedules in a project.

        :param project_id: project UUID.
        :return: The list of recurring automation schedules in a project.
        """
        return [ScheduledTaskView.of(row) for row in await self._ops.list_scheduled_tasks(project_id)]

    async def create_schedule(self, project_id: UUID, body: ScheduledTaskCreate, *, actor: str) -> ScheduledTaskView:
        """
        Create a cron-based automation schedule after validating its cron expression.

        :param project_id: project UUID.
        :param body: schedule parameters.
        :param actor: acting operator label.
        """
        if await self._enterprise.get_project(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        now = self._clock()
        try:
            next_run = next_cron_run(body.cron_expr, now)
        except InvalidCronError as error:
            raise InvalidRequestError(str(error)) from error

        task = ScheduledTask(
            project_id=project_id,
            vm_id=body.vm_id,
            name=body.name.strip(),
            action=body.action,
            cron_expr=body.cron_expr.strip(),
            payload=dict(body.payload),
            enabled=body.enabled,
            next_run_at=next_run,
            created_at=now,
        )
        await self._ops.add_scheduled_task(task)
        self._audit.identity_event(
            actor=actor, action=f"automation.schedule.create:{body.action}", project_id=project_id
        )
        return ScheduledTaskView.of(task)

    async def run_schedule_now(self, project_id: UUID, schedule_id: UUID, *, actor: str) -> ScheduledTaskRunResult:
        """
        Execute a schedule run marker immediately and advance its next cron occurrence.

        :param project_id: project UUID.
        :param schedule_id: schedule UUID.
        :param actor: acting operator label.
        """
        row = await self._ops.get_scheduled_task(project_id, schedule_id)
        if row is None:
            raise InvalidRequestError("scheduled task not found")

        now = self._clock()
        row.last_run_at = now
        row.last_status = "TRIGGERED"
        row.next_run_at = next_cron_run(row.cron_expr, now)

        self._audit.identity_event(actor=actor, action=f"automation.schedule.run:{row.action}", project_id=project_id)
        return ScheduledTaskRunResult(
            schedule_id=row.id,
            status=row.last_status,
            next_run_at_unix_ms=int(row.next_run_at.timestamp() * 1000),
        )

    async def run_due_schedules(
        self,
        dispatchers: ScheduleDispatchers | None = None,
        *,
        on_dispatched: Callable[[], None] | None = None,
    ) -> int:
        """
        Fire all enabled cron scheduled tasks due at or before ``now`` and advance their next run.

        :param dispatchers: execution services available during this tick.
        :param on_dispatched: optional callback invoked when at least one async task was queued.
        :return: number of scheduled tasks processed.
        """
        now = self._clock()
        dispatchers = dispatchers or ScheduleDispatchers()
        due = await self._ops.due_scheduled_tasks(now)
        queued_any = False
        for row in due:
            row.last_run_at = now
            row.next_run_at = next_cron_run(row.cron_expr, now)
            row.last_status = await dispatch_due_schedule(row, self._vms, dispatchers=dispatchers, now=now)
            if row.last_status == "DISPATCHED":
                queued_any = True

            self._audit.identity_event(
                actor="system:scheduler",
                action=f"automation.schedule.tick:{row.action}",
                project_id=row.project_id,
            )

        if queued_any and on_dispatched is not None:
            on_dispatched()

        return len(due)

    async def delete_schedule(self, project_id: UUID, schedule_id: UUID) -> None:
        """
        Delete an automation schedule.

        :param project_id: project UUID.
        :param schedule_id: schedule UUID.
        """
        row = await self._ops.get_scheduled_task(project_id, schedule_id)
        if row is None:
            raise InvalidRequestError("scheduled task not found")

        await self._ops.delete_scheduled_task(row)

    async def list_profiles(self, *, kind: str | None = None) -> list[ResourceProfileView]:
        """
        List reusable VM and host configuration profiles.

        :param kind: optional ``vm`` or ``host`` filter.
        :return: The list of reusable VM and host configuration profiles.
        """
        return [ResourceProfileView.of(p) for p in await self._ops.list_profiles(kind=kind)]

    async def create_profile(self, body: ResourceProfileCreate, *, actor: str) -> ResourceProfileView:
        """
        Save a reusable VM sizing/hardware or host configuration profile.

        :param body: profile configuration.
        :param actor: acting platform admin label.
        """
        profile = ResourceProfile(
            kind=body.kind,
            name=body.name.strip(),
            description=body.description.strip(),
            spec=dict(body.spec),
            created_at=self._clock(),
        )
        try:
            await self._ops.add_profile(profile)
        except DuplicateError as error:
            raise InvalidRequestError(f"profile {body.name!r} already exists") from error

        self._audit.identity_event(actor=actor, action=f"automation.profile.create:{body.kind}")
        return ResourceProfileView.of(profile)

    async def delete_profile(self, profile_id: UUID) -> None:
        """
        Remove a reusable resource profile.

        :param profile_id: profile UUID.
        """
        profile = await self._ops.get_profile(profile_id)
        if profile is None:
            raise InvalidRequestError("resource profile not found")

        await self._ops.delete_profile(profile)

    async def list_tokens(self) -> list[ApiTokenView]:
        """
        Return metadata for all minted Bearer API tokens.

        :return: Metadata for all minted Bearer API tokens.
        """
        return [ApiTokenView.of(t) for t in await self._ops.list_api_tokens()]

    async def create_token(self, body: ApiTokenCreate, *, principal: Principal) -> ApiTokenCreatedView:
        """
        Mint a scoped programmatic Bearer API token and return its plaintext value once.

        :param body: token name, privileges, scopes and optional TTL in days.
        :param principal: minting platform admin principal.
        """
        raw, prefix, digest = generate_api_token()
        now = self._clock()
        expires_at = (now + timedelta(days=body.expires_in_days)) if body.expires_in_days is not None else None

        token = ApiToken(
            name=body.name.strip(),
            token_hash=digest,
            token_prefix=prefix,
            user_id=principal.user_id,
            platform_admin=body.platform_admin,
            scopes=list(body.scopes),
            expires_at=expires_at,
            created_at=now,
        )
        await self._ops.add_api_token(token)
        self._audit.identity_event(actor=principal.actor, action="automation.token.create", user_id=principal.user_id)
        view = ApiTokenView.of(token)
        return ApiTokenCreatedView(**view.model_dump(), plaintext_token=raw)

    async def revoke_token(self, token_id: UUID, *, actor: str) -> None:
        """
        Revoke an existing API token immediately.

        :param token_id: token UUID.
        :param actor: acting admin label.
        """
        token = await self._ops.get_api_token(token_id)
        if token is None:
            raise InvalidRequestError("API token not found")

        token.revoked = True
        self._audit.identity_event(actor=actor, action="automation.token.revoke", user_id=token.user_id)

    async def authenticate_bearer(self, plaintext_token: str) -> Principal | None:
        """
        Resolve a Bearer API token string to an authenticated ``Principal``, or ``None``.

        :param plaintext_token: Bearer secret token from Authorization header.
        :return: A Bearer API token string to an authenticated ``Principal``, or ``None``.
        """
        if not plaintext_token.startswith(TOKEN_PREFIX):
            return None

        row = await self._ops.get_api_token_by_hash(hash_api_token(plaintext_token))
        if row is None or row.revoked:
            return None

        now = self._clock()
        is_expired = row.expires_at is not None and row.expires_at <= now
        if is_expired:
            return None

        row.last_used_at = now
        if row.user_id is not None:
            grants = await self._users.membership_grants(row.user_id)
            return build_principal(
                user_id=row.user_id,
                display_name=f"token:{row.name}",
                platform_admin=row.platform_admin,
                grants=grants,
            )

        return Principal(
            user_id=None,
            display_name=f"token:{row.name}",
            platform_admin=row.platform_admin,
        )
