"""
SQLAlchemy repository for KMS encryption keys, disk encryption bindings, and multi-site federation peers.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import Cluster, DiskEncryptionBinding, FederationSite, KmsKey, ManagedVm, Node, VirtualDisk

__all__ = ["KmsFederationRepository"]


class KmsFederationRepository:
    """
    Async persistence helpers for KMS keys, encrypted disk bindings, and federation sites.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the request async database session.

        :param session: active async session.
        """
        self._session = session

    async def list_keys(self, *, project_id: UUID | None = None) -> list[KmsKey]:
        """
        List global KMS keys and optional ``project_id``-scoped KMS keys.

        :param project_id: optional project UUID filter (includes global keys where ``project_id IS NULL``).
        :return: The list of global KMS keys and optional ``project_id``-scoped KMS keys.
        """
        stmt = select(KmsKey).order_by(KmsKey.name)
        if project_id is not None:
            stmt = stmt.where((KmsKey.project_id == project_id) | KmsKey.project_id.is_(None))

        return list((await self._session.scalars(stmt)).all())

    async def get_key(self, key_id: UUID) -> KmsKey | None:
        """
        Return one ``KmsKey`` by UUID.

        :param key_id: KMS key UUID.
        :return: One ``KmsKey`` by UUID.
        """
        return await self._session.get(KmsKey, key_id)

    async def add_key(self, key: KmsKey) -> None:
        """
        Persist a ``KmsKey`` row or raise ``DuplicateError`` on unique name/UUID conflict.

        :param key: KMS key ORM entity.
        """
        self._session.add(key)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(f"KMS key '{key.name}' already exists") from error

    async def delete_key(self, key: KmsKey) -> None:
        """
        Delete an unused ``KmsKey`` row or raise ``DuplicateError`` if still bound to disks.

        :param key: KMS key ORM entity.
        """
        try:
            await self._session.delete(key)
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError("cannot delete KMS key still referenced by encrypted disks") from error

    async def list_bindings(self, *, project_id: UUID | None = None) -> list[DiskEncryptionBinding]:
        """
        List disk-to-KMS bindings globally or for ``project_id``.

        :param project_id: optional project UUID filter.
        :return: The list of disk-to-KMS bindings globally or for ``project_id``.
        """
        stmt = select(DiskEncryptionBinding).order_by(DiskEncryptionBinding.created_at.desc())
        if project_id is not None:
            stmt = stmt.where(DiskEncryptionBinding.project_id == project_id)

        return list((await self._session.scalars(stmt)).all())

    async def get_disk(self, disk_id: UUID) -> VirtualDisk | None:
        """
        Return one ``VirtualDisk`` row by UUID.

        :param disk_id: virtual disk UUID.
        :return: One ``VirtualDisk`` row by UUID.
        """
        return await self._session.get(VirtualDisk, disk_id)

    async def get_binding_by_disk(self, disk_id: UUID) -> DiskEncryptionBinding | None:
        """
        Return existing encryption binding for ``disk_id``.

        :param disk_id: virtual disk UUID.
        :return: Existing encryption binding for ``disk_id``.
        """
        stmt = select(DiskEncryptionBinding).where(DiskEncryptionBinding.disk_id == disk_id)
        return (await self._session.scalars(stmt)).one_or_none()

    async def save_binding(self, binding: DiskEncryptionBinding) -> None:
        """
        Persist or update a ``DiskEncryptionBinding`` row.

        :param binding: binding ORM entity.
        """
        self._session.add(binding)
        await self._session.flush()

    async def list_active_nodes(self) -> list[Node]:
        """
        List all non-revoked nodes for pushing KMS libvirt secrets.

        :return: All non-revoked nodes for pushing KMS libvirt secrets.
        """
        stmt = select(Node).where(Node.revoked.is_(False)).order_by(Node.name)
        return list((await self._session.scalars(stmt)).all())

    async def list_sites(self) -> list[FederationSite]:
        """
        List all registered control-plane federation sites.

        :return: All registered control-plane federation sites.
        """
        stmt = select(FederationSite).order_by(FederationSite.is_self.desc(), FederationSite.name)
        return list((await self._session.scalars(stmt)).all())

    async def get_site(self, site_id: UUID) -> FederationSite | None:
        """
        Fetch one ``FederationSite`` by UUID.

        :param site_id: federation site UUID.
        :return: One ``FederationSite`` by UUID.
        """
        return await self._session.get(FederationSite, site_id)

    async def add_site(self, site: FederationSite) -> None:
        """
        Persist a ``FederationSite`` row or raise ``DuplicateError``.

        :param site: site ORM entity.
        """
        self._session.add(site)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(f"federation site '{site.name}' already exists") from error

    async def delete_site(self, site: FederationSite) -> None:
        """
        Remove a registered federation peer site.

        :param site: site ORM entity.
        """
        await self._session.delete(site)
        await self._session.flush()

    async def local_cluster_and_vm_counts(self) -> tuple[int, int]:
        """
        Return local cluster count and non-deleted managed VM count for heartbeat telemetry.

        :return: Local cluster count and non-deleted managed VM count for heartbeat telemetry.
        """
        clusters = int((await self._session.scalar(select(func.count()).select_from(Cluster))) or 0)
        vms = int(
            (
                await self._session.scalar(
                    select(func.count()).select_from(ManagedVm).where(ManagedVm.deleted_at.is_(None))
                )
            )
            or 0
        )
        return clusters, vms
