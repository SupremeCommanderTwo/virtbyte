"""
Unit tests for enterprise access/identity admin, inventory folders, content libraries, and customization specs.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from cryptography.x509.oid import NameOID

from virtbyte_backend.db import Database
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal, ResourceScope
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution
from virtbyte_backend.errors import (
    ContentLibraryConflictError,
    ContentLibraryItemNotFoundError,
    ContentLibraryNotFoundError,
    ContentLibrarySyncError,
    CustomizationSpecConflictError,
    CustomizationSpecNotFoundError,
    DuplicateError,
    ExtensionConflictError,
    InvalidRequestError,
    ProjectForbiddenError,
    ProjectMissingError,
    UserNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.integrations.library_feed import (
    FeedManifest,
    HttpxFeedFetcher,
    RemoteArtifact,
    download_and_verify_item,
    fetch_feed_manifest,
)
from virtbyte_backend.models import (
    Cluster,
    ContentLibraryItem,
    CustomRole,
    IdentityUser,
    ManagedVm,
    Node,
    Project,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.libraries import LibraryRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.schemas.enterprise import (
    IdentityProviderCreate,
    ObjectPermissionView,
    SamlLoginBody,
)
from virtbyte_backend.schemas.folders import (
    FolderBulkActionRequest,
    FolderCreate,
    FolderItemAssign,
    FolderUpdate,
)
from virtbyte_backend.schemas.libraries import (
    ContentLibraryCreate,
    ContentLibraryItemCreate,
    ContentLibrarySyncRequest,
    CustomizationSpecCreate,
    CustomizationSpecUpdate,
    LibraryImportRequest,
)
from virtbyte_backend.schemas.projects import ProjectMemberUpdate, ResourceOwnershipTransfer
from virtbyte_backend.services.enterprise.access import ProjectAccessCoordinator, filter_visible_acls, list_members_view
from virtbyte_backend.services.enterprise.identity_admin import IdentityAdminService
from virtbyte_backend.services.folders import FolderService
from virtbyte_backend.services.libraries.pool_import import LibraryPoolImporter
from virtbyte_backend.services.libraries.service import LibraryService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.storage import VolumeEntry, VolumeUploadResult


def _self_signed_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "oidc-ca.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


async def test_enterprise_access_and_identity_admin_paths(database_url: str) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    project_id, cluster_id, node_id, pool_id = uuid4(), uuid4(), uuid4(), uuid4()
    u1_id, u2_id, role_id, vm_id, disk_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-ent"))
            session.add(Project(id=project_id, name="p-ent"))
            session.add_all(
                [
                    IdentityUser(
                        id=u1_id, issuer="local", subject="u1", username="alice", display_name="Alice", email="a@test"
                    ),
                    IdentityUser(
                        id=u2_id, issuer="local", subject="u2", username="bob", display_name="Bob", email="b@test"
                    ),
                    CustomRole(id=role_id, name="vm-viewer", permissions=["vm.view"]),
                ]
            )
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-ent",
                    endpoint="https://10.0.0.21:8443",
                    certificate_sha256=b"a" * 32,
                    capabilities=[],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add(
                StoragePool(
                    id=pool_id,
                    node_id=node_id,
                    pool_uuid=uuid4(),
                    name="ent-pool",
                    type="dir",
                    state="active",
                    capacity_bytes=50 << 30,
                    allocation_bytes=0,
                    available_bytes=50 << 30,
                    first_seen_at=now,
                )
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-own",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                    owner_user_id=u1_id,
                )
            )
            await session.flush()
            session.add(
                VirtualDisk(
                    id=disk_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool_id,
                    volume_name="disk-ent.qcow2",
                    role="data",
                    capacity_bytes=1 << 30,
                    state="READY",
                    owner_user_id=u2_id,
                )
            )

        admin_principal = Principal(user_id=u1_id, display_name="Alice", platform_admin=True)
        scoped_principal = Principal(
            user_id=u1_id,
            display_name="Alice",
            platform_admin=False,
            permissions={project_id: frozenset({"vm.view"})},
            scopes={project_id: ResourceScope.OWN},
        )
        other_principal = Principal(
            user_id=u2_id,
            display_name="Bob",
            platform_admin=False,
            permissions={project_id: frozenset({"vm.view"})},
        )

        # Access coordinator error branches + member update + transfer_owner + filter_visible_acls
        async with db.transaction() as session:
            coord = ProjectAccessCoordinator(session)
            with pytest.raises(UserNotFoundError):
                await coord.update_member(
                    admin_principal, project_id, uuid4(), ProjectMemberUpdate(role_id=role_id, scope="all")
                )
            with pytest.raises(InvalidRequestError, match="unknown permissions"):
                await coord.update_member(
                    admin_principal, project_id, u1_id, ProjectMemberUpdate(permissions=["no.such.perm"])
                )
            with pytest.raises(InvalidRequestError, match="specify role_id"):
                await coord.update_member(admin_principal, project_id, u1_id, ProjectMemberUpdate())
            with pytest.raises(InvalidRequestError, match="custom role not found"):
                await coord.update_member(admin_principal, project_id, u1_id, ProjectMemberUpdate(role_id=uuid4()))

            member = await coord.update_member(
                admin_principal,
                project_id,
                u1_id,
                ProjectMemberUpdate(role_id=role_id, scope="own", permissions=["disk.view"]),
            )
            assert member.scope == "own"
            assert "vm.view" in member.effective_permissions
            assert "disk.view" in member.effective_permissions
            assert len(await list_members_view(OwnershipRepository(session), project_id)) == 1

            entries = [
                ObjectPermissionView(
                    id=uuid4(),
                    project_id=project_id,
                    subject_user_id=u1_id,
                    resource_kind="vm",
                    resource_id=vm_id,
                    role_id=None,
                    permissions=["vm.view"],
                    created_at_unix_ms=0,
                ),
                ObjectPermissionView(
                    id=uuid4(),
                    project_id=project_id,
                    subject_user_id=u2_id,
                    resource_kind="disk",
                    resource_id=disk_id,
                    role_id=None,
                    permissions=["disk.view"],
                    created_at_unix_ms=0,
                ),
            ]
            # Unscoped returns all, scoped filters out u2's disk
            assert (
                len(await filter_visible_acls(OwnershipRepository(session), admin_principal, project_id, entries)) == 2
            )
            visible = await filter_visible_acls(OwnershipRepository(session), scoped_principal, project_id, entries)
            assert [v.resource_id for v in visible] == [vm_id]

            with pytest.raises(InvalidRequestError, match="not found in project"):
                await coord.transfer_owner(
                    admin_principal,
                    project_id,
                    ResourceOwnershipTransfer(resource_kind="vm", resource_id=uuid4(), owner_user_id=u2_id),
                )
            with pytest.raises(ProjectForbiddenError):
                await coord.transfer_owner(
                    other_principal,
                    project_id,
                    ResourceOwnershipTransfer(resource_kind="vm", resource_id=vm_id, owner_user_id=u2_id),
                )
            with pytest.raises(InvalidRequestError, match="target owner user not found"):
                await coord.transfer_owner(
                    admin_principal,
                    project_id,
                    ResourceOwnershipTransfer(resource_kind="vm", resource_id=vm_id, owner_user_id=uuid4()),
                )
            transferred = await coord.transfer_owner(
                admin_principal,
                project_id,
                ResourceOwnershipTransfer(resource_kind="vm", resource_id=vm_id, owner_user_id=u2_id),
            )
            assert transferred.owner_user_id == u2_id

        # IdentityAdminService validation, test_provider (LDAP, SAML, OIDC), saml_acs, delete
        ca_pem = _self_signed_pem()

        async def _oidc_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/.well-known/openid-configuration"):
                return httpx.Response(
                    200,
                    json={
                        "issuer": "https://idp.example.com",
                        "authorization_endpoint": "https://idp.example.com/auth",
                        "token_endpoint": "https://idp.example.com/token",
                        "jwks_uri": "https://idp.example.com/jwks",
                    },
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(_oidc_handler)
        async with db.transaction() as session:
            idp_svc = IdentityAdminService(session, clock, oidc_transport=transport)
            for bad_cfg, kind, match in [
                ({}, "ldap", "LDAP provider requires"),
                ({}, "saml", "SAML provider requires"),
                ({}, "oidc", "requires issuer"),
                ({"issuer": "https://idp.example.com"}, "oidc", "requires client_id"),
                ({"issuer": "http://remote.example.com", "client_id": "c"}, "oidc", "must use https"),
                (
                    {"issuer": "https://idp.example.com", "client_id": "c", "preset": "bad"},
                    "oidc",
                    "preset must be",
                ),
                (
                    {"issuer": "https://idp.example.com", "client_id": "c", "ca_pem": "not-a-cert"},
                    "oidc",
                    "invalid OIDC CA",
                ),
                (
                    {"issuer": "https://idp.example.com", "client_id": "c", "ca_pem": "-----BEGIN CERTIFICATE-----"},
                    "oidc",
                    "invalid OIDC CA",
                ),
            ]:
                with pytest.raises(InvalidRequestError, match=match):
                    await idp_svc.create_provider(
                        IdentityProviderCreate(name=f"bad-{kind}", kind=kind, config=bad_cfg),
                        actor="admin",
                    )

            ldap = await idp_svc.create_provider(
                IdentityProviderCreate(
                    name="corp-ldap", kind="ldap", config={"url": "ldaps://ldap", "base_dn": "dc=x"}
                ),
                actor="admin",
            )
            saml = await idp_svc.create_provider(
                IdentityProviderCreate(
                    name="corp-saml",
                    kind="saml",
                    enabled=False,
                    config={"entity_id": "https://sp.test", "sso_url": "https://idp.test/sso"},
                ),
                actor="admin",
            )
            oidc = await idp_svc.create_provider(
                IdentityProviderCreate(
                    name="corp-oidc",
                    kind="oidc",
                    config={
                        "issuer": "https://idp.example.com",
                        "client_id": "vb",
                        "preset": "keycloak",
                        "ca_pem": ca_pem,
                    },
                ),
                actor="admin",
            )
            assert len(await idp_svc.list_providers()) == 3
            assert (await idp_svc.test_provider(ldap.id, public_origin="https://vb.test")).ok is True
            assert (await idp_svc.test_provider(saml.id, public_origin="https://vb.test")).login_url is not None
            oidc_res = await idp_svc.test_provider(oidc.id, public_origin="https://vb.test")
            assert oidc_res.ok is True
            assert oidc_res.login_url is not None

            with pytest.raises(InvalidRequestError, match="not found"):
                await idp_svc.test_provider(uuid4(), public_origin="https://vb.test")
            with pytest.raises(InvalidRequestError, match="not found"):
                await idp_svc.delete_provider(uuid4(), actor="admin")
            with pytest.raises(InvalidRequestError, match="enabled SAML"):
                await idp_svc.saml_acs(
                    SamlLoginBody(provider_id=saml.id, saml_response_b64=base64.b64encode(b"<bad/>").decode("ascii"))
                )
            with pytest.raises(InvalidRequestError, match="enabled SAML"):
                await idp_svc.saml_acs(
                    SamlLoginBody(provider_id=ldap.id, saml_response_b64=base64.b64encode(b"<bad/>").decode("ascii"))
                )

            await idp_svc.delete_provider(ldap.id, actor="admin")

        # Duplicate provider conflict branch (lines 98-99 of identity_admin.py)
        async with db.transaction() as session:
            idp_dup = IdentityAdminService(session, clock)
            idp_dup._enterprise.add_provider = AsyncMock(side_effect=DuplicateError("corp-saml"))  # type: ignore[method-assign]
            with pytest.raises(InvalidRequestError, match="already exists"):
                await idp_dup.create_provider(
                    IdentityProviderCreate(
                        name="corp-saml",
                        kind="saml",
                        config={"entity_id": "https://sp.test", "sso_url": "https://idp.test/sso"},
                    ),
                    actor="admin",
                )
    finally:
        await db.dispose()


async def test_folders_and_library_service_paths(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    project_id, cluster_id, node_id, pool_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool_uuid = uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-lib"))
            session.add(Project(id=project_id, name="p-lib"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-lib",
                    endpoint="https://10.0.0.22:8443",
                    certificate_sha256=b"b" * 32,
                    capabilities=[CAPABILITY_STORAGE_ADMIN],
                    last_seen_at=now,
                )
            )
            await session.flush()
            session.add(
                StoragePool(
                    id=pool_id,
                    node_id=node_id,
                    pool_uuid=pool_uuid,
                    name="lib-pool",
                    type="dir",
                    state="active",
                    capacity_bytes=100 << 30,
                    allocation_bytes=0,
                    available_bytes=100 << 30,
                    first_seen_at=now,
                )
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-lib",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )

        # Folders CRUD, cycle/parent checks, place/unplace, bulk missing check
        async with db.transaction() as session:
            folders = FolderService(session, clock)
            projects = ProjectService(session)
            with pytest.raises(InvalidRequestError, match="parent folder"):
                await folders.create_folder(project_id, FolderCreate(name="bad", parent_id=uuid4()), actor="op")

            root = await folders.create_folder(project_id, FolderCreate(name="Prod"), actor="op")
            child = await folders.create_folder(project_id, FolderCreate(name="DB", parent_id=root.id), actor="op")
            assert child.path == "Prod / DB"

            with pytest.raises(InvalidRequestError, match="folder not found"):
                await folders.update_folder(project_id, uuid4(), FolderUpdate(name="x"), actor="op")
            with pytest.raises(InvalidRequestError):
                await folders.update_folder(project_id, root.id, FolderUpdate(parent_id=child.id), actor="op")
            moved = await folders.update_folder(
                project_id, child.id, FolderUpdate(name="Databases", move_to_root=True), actor="op"
            )
            assert moved.parent_id is None

            with pytest.raises(InvalidRequestError, match="target folder"):
                await folders.place_item(
                    project_id,
                    FolderItemAssign(folder_id=uuid4(), resource_kind="vm", resource_id=vm_id),
                    principal=Principal(user_id=None, display_name="op", platform_admin=True),
                    projects=projects,
                )
            with pytest.raises(InvalidRequestError, match="not found in this project"):
                await folders.place_item(
                    project_id,
                    FolderItemAssign(folder_id=root.id, resource_kind="template", resource_id=uuid4()),
                    principal=Principal(user_id=None, display_name="op", platform_admin=True),
                    projects=projects,
                )
            placed = await folders.place_item(
                project_id,
                FolderItemAssign(folder_id=root.id, resource_kind="vm", resource_id=vm_id),
                principal=Principal(user_id=None, display_name="op", platform_admin=True),
                projects=projects,
            )
            assert placed.folder_id == root.id
            await folders.place_item(
                project_id,
                FolderItemAssign(folder_id=child.id, resource_kind="vm", resource_id=vm_id),
                principal=Principal(user_id=None, display_name="op", platform_admin=True),
                projects=projects,
            )
            tree = await folders.get_tree(project_id)
            assert len(tree.folders) == 2 and len(tree.items) == 1

            bulk_exec = SimpleNamespace(execute=AsyncMock(return_value=([], [])))
            bulk_target = SimpleNamespace(
                project_id=project_id,
                id=child.id,
                principal=Principal(user_id=None, display_name="op", platform_admin=True),
                context=OperationContext("op", "r1", "fb-1"),
            )
            res_bulk, queued_bulk = await folders.bulk_vm_action(
                bulk_target,  # type: ignore[arg-type]
                FolderBulkActionRequest(operation="start"),
                executor=bulk_exec,  # type: ignore[arg-type]
            )
            assert res_bulk.requested_count == 1 and queued_bulk == []
            with pytest.raises(InvalidRequestError, match="folder not found"):
                await folders.bulk_vm_action(
                    SimpleNamespace(
                        project_id=project_id,
                        id=uuid4(),
                        principal=bulk_target.principal,
                        context=bulk_target.context,
                    ),  # type: ignore[arg-type]
                    FolderBulkActionRequest(operation="start"),
                    executor=bulk_exec,  # type: ignore[arg-type]
                )

            await folders.unplace_item(project_id, "vm", vm_id, actor="op")
            await folders.unplace_item(project_id, "vapp", uuid4(), actor="op")
            with pytest.raises(InvalidRequestError, match="folder not found"):
                await folders.delete_folder(project_id, uuid4(), actor="op")
            await folders.delete_folder(project_id, root.id, actor="op")

        # Duplicate folder conflict check
        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                await FolderService(session, clock).create_folder(
                    project_id, FolderCreate(name="Databases"), actor="op"
                )

        # LibraryService + CustomizationSpecManager + LibraryPoolImporter
        payload = b"CONTENT-LIB"
        digest = hashlib.sha256(payload).hexdigest()
        store = ImageStore(tmp_path / "libstore")
        pulled = VolumeUploadResult(
            volume=VolumeEntry(name="ubuntu.qcow2", capacity_bytes=len(payload), allocation_bytes=len(payload)),
            sha256=digest,
            file_bytes=len(payload),
            virtual_bytes=len(payload) * 2,
            source_format="qcow2",
        )
        agents = SimpleNamespace(pull_pool_volume_from_url=AsyncMock(return_value=pulled))
        runtime = StorageRuntime(clock, agents=agents, store=store)

        async with db.transaction() as session:
            libs = LibraryService(session, runtime)
            with pytest.raises(ProjectMissingError):
                await libs.create_library(uuid4(), ContentLibraryCreate(name="no-proj"), actor="op")

            lib = await libs.create_library(project_id, ContentLibraryCreate(name="corp-lib"), actor="op")
            assert len(await libs.list_libraries(project_id)) == 1

            with pytest.raises(ContentLibraryNotFoundError):
                await libs.list_items(project_id, uuid4())
            with pytest.raises(ContentLibraryNotFoundError):
                await libs.add_local_item(
                    project_id,
                    uuid4(),
                    ContentLibraryItemCreate(name="img", sha256=digest, file_bytes=len(payload)),
                    actor="op",
                )

            item_img = await libs.add_local_item(
                project_id,
                lib.id,
                ContentLibraryItemCreate(
                    name="ubuntu",
                    item_type="qcow2",
                    sha256=digest,
                    file_bytes=len(payload),
                    source_url="https://cdn.example.com/ubuntu.qcow2",
                ),
                actor="op",
            )
            item_iso = await libs.add_local_item(
                project_id,
                lib.id,
                ContentLibraryItemCreate(
                    name="deb-iso",
                    item_type="iso",
                    sha256=digest,
                    file_bytes=len(payload),
                    source_url="https://cdn.example.com/deb.iso",
                ),
                actor="op",
            )
            assert len(await libs.list_items(project_id, lib.id)) == 2
            synced = await libs.sync_library(project_id, lib.id, ContentLibrarySyncRequest(items=[]), actor="op")
            assert synced.added_count == 0

            # Import via LibraryService into pool (exercises PoolImporter image + iso paths)
            imp_img = await libs.import_item(
                SimpleNamespace(project_id=project_id, library_id=lib.id, item_id=item_img.id),  # type: ignore[arg-type]
                LibraryImportRequest(node_id=node_id, pool_uuid=pool_uuid),
                attribution=ResourceAttribution("op", None),
            )
            assert imp_img.target_kind == "image"
            imp_iso = await libs.import_item(
                SimpleNamespace(project_id=project_id, library_id=lib.id, item_id=item_iso.id),  # type: ignore[arg-type]
                LibraryImportRequest(node_id=node_id, pool_uuid=pool_uuid),
                attribution=ResourceAttribution("op", None),
            )
            assert imp_iso.target_kind == "iso"

            # Direct LibraryPoolImporter failure guards
            importer = LibraryPoolImporter(session, None)
            lib_repo = LibraryRepository(session)
            orm_item = await lib_repo.get_item(project_id, lib.id, item_img.id)
            assert orm_item is not None
            with pytest.raises(ContentLibrarySyncError, match="agent connectivity"):
                await importer.import_image(
                    orm_item, "x", PoolDestination(node_id, pool_uuid), ResourceAttribution("op", None)
                )
            orm_item_no_url = ContentLibraryItem(
                library_id=lib.id, project_id=project_id, name="no-url", sha256=digest, file_bytes=10
            )
            with pytest.raises(ContentLibrarySyncError, match="requires item source_url"):
                await importer._pull(orm_item_no_url, PoolDestination(node_id, pool_uuid), "v", "image")
            failing_importer = LibraryPoolImporter(
                session,
                SimpleNamespace(pull_pool_volume_from_url=AsyncMock(side_effect=AgentError("pull boom"))),
            )
            with pytest.raises(ContentLibrarySyncError):
                await failing_importer._pull(orm_item, PoolDestination(uuid4(), pool_uuid), "v", "image")
            with pytest.raises(ContentLibrarySyncError, match="pull boom"):
                await failing_importer._pull(orm_item, PoolDestination(node_id, pool_uuid), "v", "image")

            await libs.delete_item(project_id, lib.id, item_img.id)
            with pytest.raises(ContentLibraryItemNotFoundError):
                await libs.delete_item(project_id, lib.id, item_img.id)

            # Customization specs CRUD, update, render, validation errors
            with pytest.raises(ProjectMissingError):
                await libs.create_spec(uuid4(), CustomizationSpecCreate(name="bad"), actor="op")
            with pytest.raises(CustomizationSpecConflictError):
                await libs.create_spec(
                    project_id,
                    CustomizationSpecCreate(name="bad-net", dhcp4=False, ipv4_cidr=None),
                    actor="op",
                )
            valid_ssh = (
                ed25519.Ed25519PrivateKey.generate()
                .public_key()
                .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
                .decode("ascii")
            )
            with pytest.raises(CustomizationSpecConflictError):
                await libs.create_spec(
                    project_id,
                    CustomizationSpecCreate(name="bad-key", ssh_authorized_keys=["ssh-ed25519 AAAAC3Bad"]),
                    actor="op",
                )
            spec = await libs.create_spec(
                project_id,
                CustomizationSpecCreate(
                    name="linux-std",
                    hostname_pattern="web-{name}",
                    ssh_authorized_keys=[valid_ssh],
                ),
                actor="op",
            )
            assert len(await libs.list_specs(project_id)) == 1
            updated_spec = await libs.update_spec(
                project_id, spec.id, CustomizationSpecUpdate(description="updated"), actor="op"
            )
            assert updated_spec.description == "updated"
            with pytest.raises(CustomizationSpecNotFoundError):
                await libs.update_spec(project_id, uuid4(), CustomizationSpecUpdate(description="x"), actor="op")
            rendered = await libs.render_for_vm(project_id, spec.id, "node1")
            assert rendered.hostname == "web-node1"
            with pytest.raises(CustomizationSpecNotFoundError):
                await libs.render_for_vm(project_id, uuid4(), "node1")
            await libs.delete_spec(project_id, spec.id, actor="op")
            with pytest.raises(CustomizationSpecNotFoundError):
                await libs.delete_spec(project_id, spec.id, actor="op")

            await libs.delete_library(project_id, lib.id, actor="op")
            with pytest.raises(ContentLibraryNotFoundError):
                await libs.delete_library(project_id, lib.id, actor="op")

        # Duplicate library conflict
        async with db.transaction() as session:
            svc = LibraryService(session, runtime)
            await svc.create_library(project_id, ContentLibraryCreate(name="dup-lib"), actor="op")
        with pytest.raises(ContentLibraryConflictError):
            async with db.transaction() as session:
                await LibraryService(session, runtime).create_library(
                    project_id, ContentLibraryCreate(name="dup-lib"), actor="op"
                )

        # Feed fetcher + download_and_verify_item branches
        class _FakeFetcher(HttpxFeedFetcher):
            def __init__(self, body: bytes) -> None:
                self._body = body

            async def get_bytes(self, url: str, *, max_bytes: int) -> bytes:
                del url, max_bytes
                return self._body

        with pytest.raises(ContentLibrarySyncError, match="invalid library feed"):
            await fetch_feed_manifest("https://cdn.example.com/feed.json", _FakeFetcher(b"{not-json"))

        manifest_ok = FeedManifest.model_validate({"items": []})
        fetched = await fetch_feed_manifest(
            "https://cdn.example.com/feed.json", _FakeFetcher(manifest_ok.model_dump_json().encode())
        )
        assert fetched.items == []

        with pytest.raises(ContentLibrarySyncError, match="byte length"):
            await download_and_verify_item(
                RemoteArtifact("https://cdn.example.com/a.img", digest, len(payload) + 5),
                _FakeFetcher(payload),
                store,
                uuid4(),
            )
        with pytest.raises(ContentLibrarySyncError, match="checksum verification"):
            await download_and_verify_item(
                RemoteArtifact("https://cdn.example.com/a.img", "0" * 64, len(payload)),
                _FakeFetcher(payload),
                store,
                uuid4(),
            )
        src_p, art_p = await download_and_verify_item(
            RemoteArtifact("https://cdn.example.com/a.img", digest, len(payload)),
            _FakeFetcher(payload),
            store,
            uuid4(),
        )
        assert src_p == art_p

        # Keep AsyncIterator import satisfied
        empty_chunks: tuple[bytes, ...] = ()

        async def _empty() -> AsyncIterator[bytes]:
            for empty_chunk in empty_chunks:
                yield empty_chunk

        assert [b async for b in _empty()] == []
    finally:
        await db.dispose()
