"""
Application service managing KMS disk encryption keys/libvirt secrets and multi-site control-plane federation.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.kms_federation import (
    FederationSiteSnapshot,
    evaluate_federation_quorum,
    generate_wrapped_dek,
    unwrap_dek_b64,
)
from virtbyte_backend.errors import DuplicateError, ExtensionConflictError, InvalidRequestError, NodeUnavailableError
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import DiskEncryptionBinding, FederationSite, KmsKey
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.kms_federation import KmsFederationRepository
from virtbyte_backend.schemas.kms_federation import (
    DiskEncryptionBindingView,
    DiskEncryptionBindRequest,
    FederationHeartbeatRequest,
    FederationQuorumSummaryView,
    FederationSiteCreate,
    FederationSiteUpdate,
    FederationSiteView,
    KmsKeyCreate,
    KmsKeyView,
    KmsSecretPushResult,
)
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.kms import LibvirtSecretSyncSpec

__all__ = ["KmsFederationService"]


class KmsFederationService:
    """
    Coordinates KMS DEK lifecycle, host libvirt secret pushes, and multi-site federation quorum state.
    """

    def __init__(
        self,
        session: AsyncSession,
        agents: AgentClient | None,
        clock: Clock,
        *,
        master_secret: str,
    ) -> None:
        """
        Bind repositories, agent transport, clock, and master KEK seed.

        :param session: request database session.
        :param agents: optional mTLS agent client.
        :param clock: current UTC clock.
        :param master_secret: backend master KEK seed string.
        """
        self._repo = KmsFederationRepository(session)
        self._audit = AuditRepository(session)
        self._agents = agents
        self._clock = clock
        self._master_secret = master_secret

    async def list_keys(self, *, project_id: UUID | None = None) -> list[KmsKeyView]:
        """
        List global or project-visible KMS encryption keys.

        :param project_id: optional project UUID filter.
        :return: The list of global or project-visible KMS encryption keys.
        """
        return [KmsKeyView.of(k) for k in await self._repo.list_keys(project_id=project_id)]

    async def create_key(self, body: KmsKeyCreate, *, actor: str) -> KmsKeyView:
        """
        Generate and envelope-wrap a new 256-bit KMS key.

        :param body: key creation parameters.
        :param actor: acting administrator label.
        """
        wrapped, fingerprint = generate_wrapped_dek(self._master_secret)
        key = KmsKey(
            project_id=body.project_id,
            name=body.name.strip(),
            provider=body.provider,
            key_alias=body.key_alias.strip(),
            cipher=body.cipher.strip(),
            wrapped_dek_b64=wrapped,
            key_fingerprint=fingerprint,
            active=True,
        )
        try:
            await self._repo.add_key(key)
        except DuplicateError as error:
            raise ExtensionConflictError(str(error)) from error

        self._audit.identity_event(actor=actor, action="kms.key.create", project_id=key.project_id)
        return KmsKeyView.of(key)

    async def rotate_key(self, key_id: UUID, *, actor: str) -> KmsKeyView:
        """
        Rotate DEK material for ``key_id``, update fingerprint/timestamp, and keep secret UUID stable.

        :param key_id: KMS key UUID.
        :param actor: acting administrator label.
        """
        key = await self._require_key(key_id)
        wrapped, fingerprint = generate_wrapped_dek(self._master_secret)
        key.wrapped_dek_b64 = wrapped
        key.key_fingerprint = fingerprint
        key.rotated_at = self._clock()

        self._audit.identity_event(actor=actor, action="kms.key.rotate", project_id=key.project_id)
        return KmsKeyView.of(key)

    async def delete_key(self, key_id: UUID, *, actor: str) -> None:
        """
        Delete an unbound KMS key and purge its secret from active hosts.

        :param key_id: KMS key UUID.
        :param actor: acting administrator label.
        """
        key = await self._require_key(key_id)
        secret_uuid = key.libvirt_secret_uuid
        project_id = key.project_id
        try:
            await self._repo.delete_key(key)
        except DuplicateError as error:
            raise ExtensionConflictError(str(error)) from error

        if self._agents is not None:
            for node in await self._repo.list_active_nodes():
                if CAPABILITY_STORAGE_ADMIN not in (node.capabilities or []):
                    continue

                try:
                    await self._agents.delete_secret(
                        node.endpoint, pin=node.certificate_sha256, secret_uuid=secret_uuid
                    )
                except AgentError:
                    continue

        self._audit.identity_event(actor=actor, action="kms.key.delete", project_id=project_id)

    async def push_key_to_hosts(self, key_id: UUID, *, actor: str) -> KmsSecretPushResult:
        """
        Unwrap ``key_id`` DEK and push it into libvirt secrets across capable active hosts.

        :param key_id: KMS key UUID.
        :param actor: acting administrator label.
        """
        key = await self._require_key(key_id)
        if self._agents is None:
            raise NodeUnavailableError("agent client is not configured")

        raw_b64 = unwrap_dek_b64(key.wrapped_dek_b64, self._master_secret)
        spec = LibvirtSecretSyncSpec(
            secret_uuid=key.libvirt_secret_uuid,
            description=f"Virtbyte KMS key {key.name} ({key.key_alias})",
            usage_name=f"kms:{key.key_alias}",
            secret_base64=raw_b64,
        )

        pushed = 0
        failed = 0
        errors: list[str] = []
        for node in await self._repo.list_active_nodes():
            if CAPABILITY_STORAGE_ADMIN not in (node.capabilities or []):
                continue

            try:
                await self._agents.apply_secret(node.endpoint, pin=node.certificate_sha256, spec=spec)
                pushed += 1
            except AgentError as error:
                failed += 1
                errors.append(f"{node.name}: {error}")

        self._audit.identity_event(actor=actor, action="kms.key.push_hosts", project_id=key.project_id)
        return KmsSecretPushResult(
            key_id=key.id,
            libvirt_secret_uuid=key.libvirt_secret_uuid,
            pushed_nodes=pushed,
            failed_nodes=failed,
            errors=errors,
        )

    async def list_disk_bindings(self, *, project_id: UUID | None = None) -> list[DiskEncryptionBindingView]:
        """
        List disk encryption bindings globally or scoped to ``project_id``.

        :param project_id: optional project UUID.
        :return: The list of disk encryption bindings globally or scoped to ``project_id``.
        """
        return [DiskEncryptionBindingView.of(b) for b in await self._repo.list_bindings(project_id=project_id)]

    async def bind_disk_encryption(
        self, disk_id: UUID, body: DiskEncryptionBindRequest, *, actor: str
    ) -> DiskEncryptionBindingView:
        """
        Bind ``disk_id`` to ``body.kms_key_id`` and optionally sync secrets across hosts.

        :param disk_id: target ``VirtualDisk`` UUID.
        :param body: encryption key and cipher format parameters.
        :param actor: acting user label.
        """
        disk = await self._repo.get_disk(disk_id)
        if disk is None:
            raise InvalidRequestError(f"disk {disk_id} not found")

        key = await self._require_key(body.kms_key_id)
        if key.project_id is not None and key.project_id != disk.project_id:
            raise InvalidRequestError("cannot bind a KMS key owned by another project")

        synced = 0
        if body.push_secrets_to_hosts and self._agents is not None:
            synced = (await self.push_key_to_hosts(key.id, actor=actor)).pushed_nodes

        existing = await self._repo.get_binding_by_disk(disk.id)
        if existing is None:
            existing = DiskEncryptionBinding(
                project_id=disk.project_id,
                disk_id=disk.id,
                kms_key_id=key.id,
                format=body.format,
                cipher=key.cipher,
                synced_nodes=synced,
            )
        else:
            existing.kms_key_id = key.id
            existing.format = body.format
            existing.cipher = key.cipher
            existing.synced_nodes = synced

        await self._repo.save_binding(existing)
        self._audit.identity_event(actor=actor, action="kms.disk.bind", project_id=disk.project_id)
        return DiskEncryptionBindingView.of(existing)

    async def list_sites(self) -> list[FederationSiteView]:
        """
        List all registered control-plane federation peer sites.

        :return: All registered control-plane federation peer sites.
        """
        return [FederationSiteView.of(site) for site in await self._repo.list_sites()]

    async def create_site(self, body: FederationSiteCreate, *, actor: str) -> FederationSiteView:
        """
        Register a peer or self site in control-plane federation.

        :param body: site name, role, region, and API URL.
        :param actor: acting administrator label.
        """
        clusters, vms = (0, 0)
        if body.is_self:
            clusters, vms = await self._repo.local_cluster_and_vm_counts()

        site = FederationSite(
            name=body.name.strip(),
            role=body.role,
            region=body.region.strip(),
            api_url=body.api_url.strip(),
            is_self=body.is_self,
            status="ONLINE",
            cluster_count=clusters,
            vm_count=vms,
            last_heartbeat_at=self._clock() if body.is_self else None,
        )
        try:
            await self._repo.add_site(site)
        except DuplicateError as error:
            raise ExtensionConflictError(str(error)) from error

        self._audit.identity_event(actor=actor, action="federation.site.create")
        return FederationSiteView.of(site)

    async def update_site(self, site_id: UUID, body: FederationSiteUpdate, *, actor: str) -> FederationSiteView:
        """
        Update role, region, API URL, or status of a federated site.

        :param site_id: site UUID.
        :param body: partial update fields.
        :param actor: acting administrator label.
        """
        site = await self._require_site(site_id)
        if body.role is not None:
            site.role = body.role

        if body.region is not None:
            site.region = body.region.strip()

        if body.api_url is not None:
            site.api_url = body.api_url.strip()

        if body.status is not None:
            site.status = body.status

        self._audit.identity_event(actor=actor, action="federation.site.update")
        return FederationSiteView.of(site)

    async def delete_site(self, site_id: UUID, *, actor: str) -> None:
        """
        Remove a federation site entry.

        :param site_id: site UUID.
        :param actor: acting administrator label.
        """
        site = await self._require_site(site_id)
        await self._repo.delete_site(site)
        self._audit.identity_event(actor=actor, action="federation.site.delete")

    async def record_heartbeat(
        self, site_id: UUID, body: FederationHeartbeatRequest, *, actor: str
    ) -> FederationSiteView:
        """
        Record live site health, replication lag, and compute inventory counts.

        :param site_id: site UUID.
        :param body: heartbeat payload (for ``is_self``, missing counts auto-read local DB).
        :param actor: acting administrator label.
        """
        site = await self._require_site(site_id)
        site.status = body.status
        site.sync_lag_seconds = body.sync_lag_seconds
        site.last_heartbeat_at = self._clock()

        auto_fill_counts = site.is_self and (body.cluster_count is None or body.vm_count is None)
        if auto_fill_counts:
            clusters, vms = await self._repo.local_cluster_and_vm_counts()
            site.cluster_count = clusters if body.cluster_count is None else body.cluster_count
            site.vm_count = vms if body.vm_count is None else body.vm_count
        else:
            if body.cluster_count is not None:
                site.cluster_count = body.cluster_count

            if body.vm_count is not None:
                site.vm_count = body.vm_count

        self._audit.identity_event(actor=actor, action="federation.site.heartbeat")
        return FederationSiteView.of(site)

    async def quorum_summary(self) -> FederationQuorumSummaryView:
        """
        Evaluate federation split-brain quorum and cross-site inventory totals.
        """
        sites = await self._repo.list_sites()
        verdict = evaluate_federation_quorum(
            [
                FederationSiteSnapshot(
                    name=s.name,
                    role=s.role,
                    status=s.status,
                    sync_lag_seconds=s.sync_lag_seconds,
                    cluster_count=s.cluster_count,
                    vm_count=s.vm_count,
                )
                for s in sites
            ]
        )
        return FederationQuorumSummaryView(
            total_sites=verdict.total_sites,
            online_sites=verdict.online_sites,
            primary_online=verdict.primary_online,
            witness_online=verdict.witness_online,
            has_quorum=verdict.has_quorum,
            healthy_replication=verdict.healthy_replication,
            total_clusters=verdict.total_clusters,
            total_vms=verdict.total_vms,
            verdict=verdict.verdict,
            sites=[FederationSiteView.of(s) for s in sites],
        )

    async def _require_key(self, key_id: UUID) -> KmsKey:
        """
        Fetch ``key_id`` or raise ``InvalidRequestError``.

        :param key_id: KMS key UUID.
        :return: ``key_id`` or raise ``InvalidRequestError``.
        """
        key = await self._repo.get_key(key_id)
        if key is None:
            raise InvalidRequestError(f"KMS key {key_id} not found")

        return key

    async def _require_site(self, site_id: UUID) -> FederationSite:
        """
        Fetch ``site_id`` or raise ``InvalidRequestError``.

        :param site_id: federation site UUID.
        :return: ``site_id`` or raise ``InvalidRequestError``.
        """
        site = await self._repo.get_site(site_id)
        if site is None:
            raise InvalidRequestError(f"federation site {site_id} not found")

        return site
