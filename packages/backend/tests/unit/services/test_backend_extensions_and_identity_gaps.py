"""
Unit tests closing coverage gaps in extensions, pool media, console/media, issuer, runtime settings, and identity.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from virtbyte_backend.db import Database
from virtbyte_backend.domain.console_access import ConsoleWorker
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.storage_transfer import ResourceAttribution, UploadStream
from virtbyte_backend.errors import (
    BackupNotFoundError,
    BackupTargetNotFoundError,
    CloudInitSnippetNotFoundError,
    ExtensionConflictError,
    ImageLimitError,
    ImageProjectMissingError,
    InvalidRequestError,
    NodeUnavailableError,
    SshKeyNotFoundError,
    VmNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    BackupTarget,
    Cluster,
    ConsoleSession,
    DiscoveredVm,
    IdentityUser,
    ImageVersion,
    ManagedVm,
    Node,
    PlatformSetting,
    Project,
    ProjectMembership,
    VmBackup,
)
from virtbyte_backend.repositories.extensions import ExtensionsRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.runtime_settings import open_image_store_for_config, restore_db_image_store
from virtbyte_backend.schemas.enterprise import BillingRateView, ProjectQuotasUpdate
from virtbyte_backend.schemas.extensions import (
    BackupReplicateRequest,
    BackupTargetCreate,
    CloudInitSnippetCreate,
    GuestSshInjectRequest,
    SshKeyCreate,
)
from virtbyte_backend.schemas.identity import ProjectRoleView, UserAdminUpdateRequest
from virtbyte_backend.schemas.images import ImageUrlPullRequest
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.security.issuer import (
    InvalidCsrError,
    IssuerError,
    NodeIssuer,
    parse_certificate_fingerprint,
    verify_possession_signature,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.browser_media import MediaAccess, MediaTarget
from virtbyte_backend.services.console import ConsoleService
from virtbyte_backend.services.enterprise.tenancy import TenancyService
from virtbyte_backend.services.extensions.backup_vault import BackupAndVaultCoordinator
from virtbyte_backend.services.extensions.guest_agent import GuestAgentCoordinator
from virtbyte_backend.services.extensions.port import ExtensionsSupport
from virtbyte_backend.services.identity.profiles import (
    apply_admin_fields,
    describe_authority,
    describe_membership,
    profile_view,
    sync_project_roles,
    update_username_if_requested,
)
from virtbyte_backend.services.images.pool_media import ImagePoolLimits, PoolMediaCoordinator
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.agent import (
    CAPABILITY_CONFIGURE,
    CAPABILITY_GUEST_AGENT,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.browser_media import CAPABILITY_BROWSER_ISO_BOOT, MediaGrant
from virtbyte_contracts.console import CAPABILITY_CONSOLE
from virtbyte_contracts.guest_device import GuestFstrimSpec, GuestPasswordSpec, GuestVcpuToggleSpec


async def test_extensions_backup_vault_and_guest_agent_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    cluster_id, node_id, project_id, vm_id, bk_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-ext2"))
            session.add(Project(id=project_id, name="p-ext2"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-ext2",
                    endpoint="https://10.0.0.51:8443",
                    certificate_sha256=b"e" * 32,
                    capabilities=[CAPABILITY_GUEST_AGENT],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-qga",
                    vcpus=2,
                    memory_bytes=1 << 30,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add(
                VmBackup(id=bk_id, project_id=project_id, vm_id=vm_id, node_id=node_id, name="bk-1", state="QUEUED")
            )

        async def _s3_fail(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="s3 down")

        async with db.transaction() as session:
            repo = ExtensionsRepository(session)
            agents = SimpleNamespace(
                inspect_guest=AsyncMock(side_effect=AgentError("qga err")),
                freeze_guest=AsyncMock(side_effect=AgentError("qga err")),
                thaw_guest=AsyncMock(side_effect=AgentError("qga err")),
                trim_guest_filesystems=AsyncMock(side_effect=AgentError("qga err")),
                sync_guest_time=AsyncMock(side_effect=AgentError("qga err")),
                set_guest_vcpus=AsyncMock(side_effect=AgentError("qga err")),
                set_guest_ssh_keys=AsyncMock(side_effect=AgentError("qga err")),
                set_guest_password=AsyncMock(side_effect=AgentError("qga err")),
            )
            support = ExtensionsSupport(repo, agents)

            vault = BackupAndVaultCoordinator(
                repo, support, s3_transport=httpx.MockTransport(_s3_fail), encryption_key="custom-key-v2"
            )
            tgt = await vault.create_backup_target(
                project_id,
                BackupTargetCreate(
                    name="s3-a",
                    kind="s3",
                    endpoint_url="https://s3.example.com",
                    bucket="bkt",
                    region="us-east-1",
                    prefix="vb",
                    access_key_id="AKIA1234",
                    secret_access_key="secret123",
                    encryption_enabled=True,
                ),
            )
            with pytest.raises(ExtensionConflictError):
                await vault.create_backup_target(
                    project_id,
                    BackupTargetCreate(
                        name="s3-a",
                        kind="s3",
                        endpoint_url="https://s3.example.com",
                        bucket="bkt",
                        region="us-east-1",
                        access_key_id="AKIA999",
                        secret_access_key="secret999",
                    ),
                )

            with pytest.raises(BackupNotFoundError):
                await vault.replicate_backup_to_s3(project_id, vm_id, uuid4(), BackupReplicateRequest(target_id=tgt.id))
            with pytest.raises(ExtensionConflictError, match="READY"):
                await vault.replicate_backup_to_s3(project_id, vm_id, bk_id, BackupReplicateRequest(target_id=tgt.id))

            bk = await session.get(VmBackup, bk_id)
            assert bk is not None
            bk.state = "READY"
            await session.flush()

            with pytest.raises(BackupTargetNotFoundError):
                await vault.replicate_backup_to_s3(project_id, vm_id, bk_id, BackupReplicateRequest(target_id=uuid4()))
            with pytest.raises(ExtensionConflictError):
                await vault.replicate_backup_to_s3(project_id, vm_id, bk_id, BackupReplicateRequest(target_id=tgt.id))

            # Corrupt target secret hits decrypt error, then delete missing target
            tgt_row = await session.get(BackupTarget, tgt.id)
            assert tgt_row is not None
            tgt_row.secret_key_enc = base64.b64encode(b"bad").decode("ascii")
            await session.flush()
            with pytest.raises(ExtensionConflictError):
                await vault.replicate_backup_to_s3(project_id, vm_id, bk_id, BackupReplicateRequest(target_id=tgt.id))

            await vault.delete_backup_target(project_id, tgt.id)
            with pytest.raises(BackupTargetNotFoundError):
                await vault.delete_backup_target(project_id, tgt.id)

            # SSH keys & cloud-init snippets conflicts / deletions
            key = await vault.create_ssh_key(
                project_id, SshKeyCreate(name="k1", public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKey k1")
            )
            with pytest.raises(ExtensionConflictError):
                await vault.create_ssh_key(
                    project_id, SshKeyCreate(name="k1", public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKey k1")
                )

            snip = await vault.create_cloud_init_snippet(
                project_id, CloudInitSnippetCreate(name="ci1", user_data="#cloud-config\n")
            )
            with pytest.raises(ExtensionConflictError):
                await vault.create_cloud_init_snippet(
                    project_id, CloudInitSnippetCreate(name="ci1", user_data="#cloud-config\n")
                )
            await vault.delete_cloud_init_snippet(project_id, snip.id)
            with pytest.raises(CloudInitSnippetNotFoundError):
                await vault.delete_cloud_init_snippet(project_id, snip.id)

            # GuestAgentCoordinator AgentError wrapping across all QGA calls + missing vault key
            qga = GuestAgentCoordinator(repo, support)
            with pytest.raises(SshKeyNotFoundError):
                await qga.inject_guest_ssh_keys(
                    project_id, vm_id, GuestSshInjectRequest(username="root", vault_key_ids=[uuid4()])
                )
            for coro in [
                qga.inspect_guest(project_id, vm_id),
                qga.freeze_guest(project_id, vm_id),
                qga.thaw_guest(project_id, vm_id),
                qga.trim_guest(project_id, vm_id, GuestFstrimSpec(mountpoint=None)),
                qga.sync_guest_time(project_id, vm_id),
                qga.set_guest_vcpus(project_id, vm_id, GuestVcpuToggleSpec(cpus="0", online=True)),
                qga.inject_guest_ssh_keys(
                    project_id, vm_id, GuestSshInjectRequest(username="root", vault_key_ids=[key.id])
                ),
                qga.set_guest_password(project_id, vm_id, GuestPasswordSpec(username="root", password="pw")),
            ]:
                with pytest.raises(NodeUnavailableError):
                    await coro

            await vault.delete_ssh_key(project_id, key.id)
            with pytest.raises(SshKeyNotFoundError):
                await vault.delete_ssh_key(project_id, key.id)

            # TenancyService quotas + default billing rate
            tenancy = TenancyService(
                session,
                Admission(session, FreshnessPolicy(timedelta(seconds=30), timedelta(seconds=60)), clock),
                clock,
            )
            q_view = await tenancy.update_quotas(
                project_id,
                ProjectQuotasUpdate(
                    max_vms=5,
                    max_vcpus=20,
                    max_memory_bytes=16 << 30,
                    max_snapshot_bytes=10 << 30,
                    max_backup_bytes=20 << 30,
                ),
                actor="op",
            )
            assert q_view.max_vms == 5
            assert isinstance(await tenancy.get_rate(None), BillingRateView)
    finally:
        await db.dispose()


async def test_console_media_pool_media_issuer_live_events_and_profiles(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_id, project_id, vm_id, img_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    u_id = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-misc"))
            session.add(Project(id=project_id, name="p-misc"))
            session.add(IdentityUser(id=u_id, issuer="local", subject="m1", username="m1", display_name="M1"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-misc",
                    endpoint="https://10.0.0.52:8443",
                    certificate_sha256=b"m" * 32,
                    capabilities=[
                        CAPABILITY_VM_ACTIONS,
                        CAPABILITY_CONSOLE,
                        CAPABILITY_CONFIGURE,
                        CAPABILITY_BROWSER_ISO_BOOT,
                        CAPABILITY_STORAGE_ADMIN,
                    ],
                    last_seen_at=now,
                )
            )
            await session.flush()
            lib_uuid = uuid4()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=lib_uuid,
                    name="vm-m",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    generation=2,
                    adopted=True,
                    origin="provisioned",
                )
            )
            session.add(
                DiscoveredVm(
                    node_id=node_id,
                    domain_uuid=lib_uuid,
                    name="vm-m",
                    state="stopped",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    first_seen_at=now,
                    state_changed_at=now,
                )
            )
            session.add(
                ImageVersion(
                    id=img_id,
                    project_id=project_id,
                    name="img-m",
                    source_sha256="a" * 64,
                    source_bytes=10,
                    node_id=node_id,
                    pool_uuid=uuid4(),
                    volume_name="img-m.qcow2",
                    state="UPLOADING",
                )
            )

        # 1. PoolMediaCoordinator error guards
        async def _empty_chunks() -> AsyncIterator[bytes]:
            yield b"0123456789"

        async with db.transaction() as session:
            pm = PoolMediaCoordinator(
                session,
                SimpleNamespace(
                    upload_pool_volume_content=AsyncMock(side_effect=AgentError("bad img")),
                    delete_pool_volume=AsyncMock(side_effect=AgentError("perm")),
                    pull_pool_volume_from_url=AsyncMock(side_effect=AgentError("pull")),
                ),
            )
            img = await session.get(ImageVersion, img_id)
            assert img is not None
            with pytest.raises(InvalidRequestError, match="bad img"):
                await pm.upload_image(img, UploadStream(_empty_chunks(), 10))
            assert img.state == ImageState.FAILED.value

            img.state = ImageState.READY.value
            img.error_code = None
            img.sha256 = "a" * 64
            img.file_bytes = 10
            img.virtual_bytes = 10
            img.source_format = "qcow2"
            with pytest.raises(InvalidRequestError, match="perm"):
                await pm.delete_image(img)

            with pytest.raises(ImageProjectMissingError):
                await pm.pull_image(
                    uuid4(),
                    ImageUrlPullRequest(
                        name="x", source_url="https://example.com/a.img", node_id=node_id, pool_uuid=uuid4()
                    ),
                    ResourceAttribution("op", None),
                    ImagePoolLimits(10, 1 << 30),
                )
            with pytest.raises(ImageLimitError):
                await pm.pull_image(
                    project_id,
                    ImageUrlPullRequest(
                        name="x", source_url="https://example.com/a.img", node_id=node_id, pool_uuid=uuid4()
                    ),
                    ResourceAttribution("op", None),
                    ImagePoolLimits(0, 1 << 30),
                )

        # 2. ConsoleService.target refusal branches + screenshot error + _verify_cross_process
        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            cs = ConsoleService(
                session, adm, ConsoleWorker(clock=clock, backend_id=uuid4(), secret="s" * 32), agents=None
            )
            admin_p = Principal(user_id=None, display_name="op", platform_admin=True)
            other_p = Principal(user_id=u_id, display_name="M1", platform_admin=False)
            rec = ConsoleSession(
                id=uuid4(),
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                actor="local-operator",
                protocol="vnc",
                browser_hash=b"b" * 32,
                ticket_hash=b"t" * 32,
                backend_id="w1",
                generation=2,
                state="GRANTED",
                created_at=now,
                connect_before=now + timedelta(seconds=30),
                expires_at=now + timedelta(minutes=5),
            )
            assert "no longer" in str(await cs.target(rec, other_p))
            rec.expires_at = now - timedelta(seconds=1)
            assert "expired" in str(await cs.target(rec, admin_p))
            rec.expires_at = now + timedelta(minutes=5)
            assert "closed" in str(await cs.target(rec, admin_p))
            assert cs._verify_cross_process(rec) is False

            with pytest.raises(VmNotFoundError):
                await cs.screenshot(project_id, uuid4())

        # 3. MediaAccess.still_allowed & _matches_start
        access = MediaAccess(db, policy, clock, 60)
        admin_p = Principal(user_id=None, display_name="op", platform_admin=True)
        grant = MediaGrant(
            session_id=uuid4(),
            project_id=project_id,
            vm_id=vm_id,
            node_id=node_id,
            libvirt_uuid=lib_uuid,
            generation=2,
            size_bytes=4096,
            staged=True,
            expires_unix_ms=int((now + timedelta(minutes=5)).timestamp() * 1000),
        )
        target = MediaTarget(endpoint="https://10.0.0.52:8443", pin=b"m" * 32, grant=grant, actor="local-operator")
        assert await access.still_allowed(target, None) is False
        assert (
            await access.still_allowed(target, Principal(user_id=u_id, display_name="m1", platform_admin=False))
            is False
        )
        assert await access.still_allowed(target, admin_p) is True

        # 4. LiveEventBus overflow + subscriber cap + close iteration
        bus = LiveEventBus()
        for i in range(5):
            bus.publish(
                LiveEventNotice(
                    seq=0,
                    occurred_at_unix_ms=i + 1,
                    source="agent",
                    kind="domain",
                    node_id=node_id,
                    cluster_id=cluster_id,
                    project_id=project_id,
                )
            )
        assert len(bus.recent(project_id=project_id, admin=False, limit=3)) == 3
        async with bus.subscribe(project_id=project_id, admin=False, replay=2) as it:
            bus.close()
            items = [x async for x in it]
            assert len(items) == 2

        # 5. runtime_settings + issuer + profile helpers
        with pytest.raises(InvalidRequestError):
            open_image_store_for_config(str(tmp_path / "does-not-exist" / "sub"))

        bad_store_dir = tmp_path / "public-dir"
        bad_store_dir.mkdir(mode=0o755)
        async with db.transaction() as session:
            session.add(PlatformSetting(key="image_dir", value=str(bad_store_dir)))
        fake_state: Any = SimpleNamespace(database=db, image_store=None, engine=None, image_worker=None)
        await restore_db_image_store(fake_state, BackendSettings(database_url=database_url), clock, workers=False)
        assert fake_state.image_store is None

        ok_store_dir = tmp_path / "private-store"
        ok_store_dir.mkdir(mode=0o700)
        async with db.transaction() as session:
            row = await session.get(PlatformSetting, "image_dir")
            assert row is not None
            row.value = str(ok_store_dir)
        restored_state: Any = SimpleNamespace(database=db, image_store=None, engine=None, image_worker=None)
        await restore_db_image_store(restored_state, BackendSettings(database_url=database_url), clock, workers=False)
        assert restored_state.image_store is not None

        # Issuer helpers
        ec_key = ec.generate_private_key(ec.SECP256R1())
        ed_key = ed25519.Ed25519PrivateKey.generate()
        with pytest.raises(InvalidCsrError):
            parse_certificate_fingerprint()
        with pytest.raises(InvalidCsrError):
            parse_certificate_fingerprint(certificate_pem="bad-pem")
        with pytest.raises(InvalidCsrError):
            parse_certificate_fingerprint(certificate_sha256="zz" * 32)
        with pytest.raises(IssuerError):
            NodeIssuer.load(tmp_path / "missing.crt", tmp_path / "missing.key", now=now)
        assert (
            verify_possession_signature(cert_pem="bad", expected_pin=b"a" * 32, payload=b"p", signature_b64="bad!")
            is False
        )
        assert ed_key is not None and ec_key is not None

        # Identity profile helpers
        async with db.transaction() as session:
            users_repo = UserRepository(session)
            user = await session.get(IdentityUser, u_id)
            assert user is not None
            await update_username_if_requested(users_repo, user, "m1-new")
            changed = apply_admin_fields(
                user,
                UserAdminUpdateRequest(
                    display_name="M1 Updated",
                    full_name="Full",
                    email="m1@test",
                    timezone="UTC",
                    locale="en",
                    new_password="Password123!",
                    platform_admin=True,
                    disabled=False,
                ),
            )
            assert changed is True
            await sync_project_roles(
                users_repo,
                u_id,
                [ProjectRoleView(project_id=project_id, role_id=None, scope="own", permissions=["vm.view"])],
            )
            pv = profile_view(
                user,
                [
                    ProjectMembership(
                        user_id=u_id, project_id=project_id, role_id=None, scope="own", permissions=["vm.view"]
                    )
                ],
                {},
            )
            assert len(pv.project_roles) == 1
            assert describe_membership(None, has_permissions=False) == "member.remove"
            assert describe_authority(False, True) == "user.disable"
            assert describe_authority(True, False) == "user.promote"
            assert describe_authority(False, False) == "user.demote"
    finally:
        await db.dispose()
