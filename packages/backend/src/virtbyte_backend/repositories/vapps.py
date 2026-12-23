"""
Repository queries and mutations for vSphere-style multi-tier vApps and member boot tiers.
"""

from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.bulk_vm import effective_power
from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import DiscoveredVm, ManagedVm, Vapp, VappMember

__all__ = ["VappRepository"]


class VappRepository:
    """
    Persistence layer for ``vapps`` and ``vapp_members``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the request-scoped SQLAlchemy async session.

        :param session: active database session.
        """
        self._session = session

    async def list_vapps(self, project_id: UUID) -> list[Vapp]:
        """
        List all vApps in ``project_id`` ordered by name.

        :param project_id: owning project UUID.
        :return: All vApps in ``project_id`` ordered by name.
        """
        statement = select(Vapp).where(Vapp.project_id == project_id).order_by(func.lower(Vapp.name))
        return list((await self._session.scalars(statement)).all())

    async def get_vapp(self, project_id: UUID, vapp_id: UUID) -> Vapp | None:
        """
        Return a single vApp in ``project_id``, or ``None``.

        :param project_id: owning project UUID.
        :param vapp_id: vApp UUID.
        :return: A single vApp in ``project_id``, or ``None``.
        """
        statement = select(Vapp).where(Vapp.project_id == project_id, Vapp.id == vapp_id)
        return await self._session.scalar(statement)

    async def add_vapp(self, vapp: Vapp) -> None:
        """
        Persist a new ``Vapp``, raising ``DuplicateError`` on name conflict.

        :param vapp: new ORM instance.
        """
        self._session.add(vapp)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(vapp.name) from error

    async def delete_vapp(self, vapp: Vapp) -> None:
        """
        Delete a ``Vapp`` and its members.

        :param vapp: ORM instance.
        """
        await self._session.delete(vapp)
        await self._session.flush()

    async def list_members_with_vms(self, vapp_ids: list[UUID]) -> list[tuple[VappMember, ManagedVm, str]]:
        """
        Return ``(VappMember, ManagedVm, observed_state)`` tuples for ``vapp_ids`` ordered by boot tier and VM name.

        :param vapp_ids: list of vApp UUIDs.
        :return: ``(VappMember, ManagedVm, observed_state)`` tuples for ``vapp_ids`` ordered by boot tier and VM name.
        """
        if not vapp_ids:
            return []

        observed = (DiscoveredVm.node_id == ManagedVm.node_id) & (DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid)
        statement = (
            select(VappMember, ManagedVm, DiscoveredVm.state)
            .join(ManagedVm, ManagedVm.id == VappMember.vm_id)
            .outerjoin(DiscoveredVm, observed)
            .where(VappMember.vapp_id.in_(vapp_ids), ManagedVm.deleted_at.is_(None))
            .order_by(VappMember.boot_order, func.lower(func.coalesce(ManagedVm.display_name, ManagedVm.name)))
        )
        rows = (await self._session.execute(statement)).all()
        return [
            (
                member,
                vm,
                effective_power(state, vm.desired_power),
            )
            for member, vm, state in rows
        ]

    async def replace_members(self, vapp_id: UUID, members: list[VappMember]) -> None:
        """
        Replace the full member tier list for ``vapp_id`` inside the active transaction.

        :param vapp_id: target vApp UUID.
        :param members: replacement member ORM rows.
        """
        await self._session.execute(delete(VappMember).where(VappMember.vapp_id == vapp_id))
        await self._session.flush()
        if members:
            self._session.add_all(members)
            await self._session.flush()

    async def flush(self) -> None:
        """
        Flush pending ORM changes to the active transaction.
        """
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError("vApp name already exists in this project") from error

    async def project_vms_by_ids(self, project_id: UUID, vm_ids: list[UUID]) -> dict[UUID, tuple[ManagedVm, str]]:
        """
        Fetch non-deleted project VMs and observed states keyed by UUID.

        :param project_id: owning project UUID.
        :param vm_ids: target VM UUIDs.
        :return: Non-deleted project VMs and observed states keyed by UUID.
        """
        if not vm_ids:
            return {}

        observed = (DiscoveredVm.node_id == ManagedVm.node_id) & (DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid)
        statement = (
            select(ManagedVm, DiscoveredVm.state)
            .outerjoin(DiscoveredVm, observed)
            .where(
                ManagedVm.project_id == project_id,
                ManagedVm.id.in_(vm_ids),
                ManagedVm.deleted_at.is_(None),
            )
        )
        rows = (await self._session.execute(statement)).all()
        return {
            vm.id: (
                vm,
                effective_power(state, vm.desired_power),
            )
            for vm, state in rows
        }
