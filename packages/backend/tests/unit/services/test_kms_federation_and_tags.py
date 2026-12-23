"""
Unit tests for KMS federation and tag management services and repositories.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    DuplicateError,
    ExtensionConflictError,
    InvalidRequestError,
    NodeUnavailableError,
    NotAuthorizedError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import Cluster, ManagedVm, Node, Project, StoragePool, Tag, VirtualDisk
from virtbyte_backend.repositories.tags import TagRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.kms_federation import (
    DiskEncryptionBindRequest,
    FederationHeartbeatRequest,
    FederationSiteCreate,
    FederationSiteUpdate,
    KmsKeyCreate,
)
from virtbyte_backend.schemas.vsphere import (
    BulkTagVmActionRequest,
    TagAssignmentCreate,
    TagCategoryCreate,
    TagCreate,
)
from virtbyte_backend.services.kms_federation import KmsFederationService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.tags import TagService
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN

ADMIN = Principal(user_id=None, display_name="admin", platform_admin=True)
NON_ADMIN = Principal(user_id=uuid4(), display_name="user", platform_admin=False)


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_kms_federation_service_and_repository_lifecycle(database_url: str) -> None:
    db = Database(database_url)
    cluster_id, node_good, node_bad = uuid4(), uuid4(), uuid4()
    project_id, other_project = uuid4(), uuid4()
    pool_id, vm_id, disk_id = uuid4(), uuid4(), uuid4()
    now = _now()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-kms"))
            session.add(Project(id=project_id, name="p-kms"))
            session.add(Project(id=other_project, name="p-other"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=node_good,
                        cluster_id=cluster_id,
                        name="n-ok",
                        endpoint="https://10.0.0.1:8443",
                        certificate_sha256=b"a" * 32,
                        capabilities=[CAPABILITY_STORAGE_ADMIN],
                    ),
                    Node(
                        id=node_bad,
                        cluster_id=cluster_id,
                        name="n-bad",
                        endpoint="https://10.0.0.2:8443",
                        certificate_sha256=b"b" * 32,
                        capabilities=[CAPABILITY_STORAGE_ADMIN],
                    ),
                ]
            )
            await session.flush()
            session.add(
                StoragePool(
                    id=pool_id,
                    node_id=node_good,
                    pool_uuid=uuid4(),
                    name="pool0",
                    type="dir",
                    state="active",
                    capacity_bytes=10 << 30,
                    allocation_bytes=1 << 30,
                    available_bytes=9 << 30,
                    first_seen_at=now,
                )
            )
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_good,
                    libvirt_uuid=uuid4(),
                    name="vm-kms",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )
            await session.flush()
            session.add(
                VirtualDisk(
                    id=disk_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    pool_id=pool_id,
                    volume_name="virtbyte-vm-kms-root.qcow2",
                    role="root",
                    slot=0,
                    capacity_bytes=10 << 30,
                    state="READY",
                )
            )

        class _FakeAgents:
            async def apply_secret(self, endpoint: str, *, pin: bytes, spec: object) -> None:
                _ = (pin, spec)
                if "10.0.0.2" in endpoint:
                    raise AgentError("unreachable")

            async def delete_secret(self, endpoint: str, *, pin: bytes, secret_uuid: object) -> None:
                _ = (pin, secret_uuid)
                if "10.0.0.2" in endpoint:
                    raise AgentError("down")

        fake_agents: Any = _FakeAgents()
        async with db.transaction() as session:
            svc = KmsFederationService(
                session,
                fake_agents,
                _now,
                master_secret="test-master-secret-seed-0001",
            )
            k1 = await svc.create_key(KmsKeyCreate(project_id=project_id, name="key1", key_alias="alias1"), actor="op")
            k2 = await svc.create_key(
                KmsKeyCreate(project_id=other_project, name="key2", key_alias="alias2"), actor="op"
            )

        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                dup_svc = KmsFederationService(
                    session,
                    fake_agents,
                    _now,
                    master_secret="test-master-secret-seed-0001",
                )
                await dup_svc.create_key(
                    KmsKeyCreate(project_id=project_id, name="key1", key_alias="alias1"), actor="op"
                )

        async with db.transaction() as session:
            svc = KmsFederationService(
                session,
                fake_agents,
                _now,
                master_secret="test-master-secret-seed-0001",
            )
            assert len(await svc.list_keys(project_id=project_id)) == 1
            rotated = await svc.rotate_key(k1.id, actor="op")
            assert rotated.rotated_at == now

            push = await svc.push_key_to_hosts(k1.id, actor="op")
            assert push.pushed_nodes == 1 and push.failed_nodes == 1

            with pytest.raises(InvalidRequestError):
                await svc.bind_disk_encryption(uuid4(), DiskEncryptionBindRequest(kms_key_id=k1.id), actor="op")
            with pytest.raises(InvalidRequestError):
                await svc.bind_disk_encryption(disk_id, DiskEncryptionBindRequest(kms_key_id=k2.id), actor="op")

            b1 = await svc.bind_disk_encryption(
                disk_id, DiskEncryptionBindRequest(kms_key_id=k1.id, format="luks"), actor="op"
            )
            b2 = await svc.bind_disk_encryption(
                disk_id,
                DiskEncryptionBindRequest(kms_key_id=k1.id, format="luks2", push_secrets_to_hosts=False),
                actor="op",
            )
            assert b2.id == b1.id and b2.format == "luks2"
            assert len(await svc.list_disk_bindings(project_id=project_id)) == 1

        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                svc = KmsFederationService(
                    session,
                    fake_agents,
                    _now,
                    master_secret="test-master-secret-seed-0001",
                )
                await svc.delete_key(k1.id, actor="op")

        async with db.transaction() as session:
            svc = KmsFederationService(
                session,
                fake_agents,
                _now,
                master_secret="test-master-secret-seed-0001",
            )
            await svc.delete_key(k2.id, actor="op")

            with pytest.raises(InvalidRequestError):
                await svc._require_key(uuid4())

            self_site = await svc.create_site(
                FederationSiteCreate(
                    name="site-a", role="primary", region="eu-west", api_url="https://a.example", is_self=True
                ),
                actor="op",
            )
            peer = await svc.create_site(
                FederationSiteCreate(name="site-b", role="witness", region="us-east", api_url="https://b.example"),
                actor="op",
            )

        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                svc = KmsFederationService(session, _FakeAgents(), _now, master_secret="test-master-secret-seed-0001")  # type: ignore[arg-type]
                await svc.create_site(
                    FederationSiteCreate(name="site-a", role="secondary", region="eu", api_url="https://c.example"),
                    actor="op",
                )

        async with db.transaction() as session:
            svc = KmsFederationService(session, _FakeAgents(), _now, master_secret="test-master-secret-seed-0001")  # type: ignore[arg-type]
            assert len(await svc.list_sites()) == 2
            updated = await svc.update_site(
                peer.id,
                FederationSiteUpdate(role="secondary", region="ap", api_url="https://b2.example", status="DEGRADED"),
                actor="op",
            )
            assert updated.status == "DEGRADED"
            hb1 = await svc.record_heartbeat(self_site.id, FederationHeartbeatRequest(status="ONLINE"), actor="op")
            assert hb1.cluster_count >= 1 and hb1.vm_count >= 1
            hb2 = await svc.record_heartbeat(
                peer.id, FederationHeartbeatRequest(status="ONLINE", cluster_count=2, vm_count=5), actor="op"
            )
            assert hb2.cluster_count == 2 and hb2.vm_count == 5
            quorum = await svc.quorum_summary()
            assert quorum.total_sites == 2
            await svc.delete_site(peer.id, actor="op")
            with pytest.raises(InvalidRequestError):
                await svc._require_site(uuid4())

        async with db.transaction() as session:
            no_agent_svc = KmsFederationService(session, None, _now, master_secret="test-master-secret-seed-0001")
            with pytest.raises(NodeUnavailableError):
                await no_agent_svc.push_key_to_hosts(k1.id, actor="op")
    finally:
        await db.dispose()


async def test_tag_service_and_repository_lifecycle(database_url: str) -> None:
    db = Database(database_url)
    project_id, cluster_id, node_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-tags"))
            session.add(Project(id=project_id, name="p-tags"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-tags",
                    endpoint="https://10.0.0.5:8443",
                    certificate_sha256=b"t" * 32,
                )
            )
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=node_id,
                    libvirt_uuid=uuid4(),
                    name="vm-tagged",
                    vcpus=1,
                    memory_bytes=512 << 20,
                    adopted=True,
                    origin="provisioned",
                )
            )

        async with db.transaction() as session:
            svc = TagService(session, _now)
            projects = ProjectService(session)

            with pytest.raises(NotAuthorizedError):
                await svc.create_category(
                    project_id, TagCategoryCreate(name="g", global_scope=True), is_platform_admin=False, actor="u"
                )

            with pytest.raises(InvalidRequestError):
                await svc.create_category(
                    project_id,
                    TagCategoryCreate(name="bad", associable_types=[]),
                    is_platform_admin=True,
                    actor="op",
                )

            global_cat = await svc.create_category(
                project_id,
                TagCategoryCreate(name="env", cardinality="single", associable_types=["vm"], global_scope=True),
                is_platform_admin=True,
                actor="op",
            )

        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                await TagService(session, _now).create_category(
                    project_id,
                    TagCategoryCreate(name="env", cardinality="single", associable_types=["vm"], global_scope=True),
                    is_platform_admin=True,
                    actor="op",
                )

        async with db.transaction() as session:
            svc = TagService(session, _now)
            projects = ProjectService(session)
            with pytest.raises(NotAuthorizedError):
                await svc.create_tag(project_id, global_cat.id, TagCreate(name="prod"), principal=NON_ADMIN)
            t1 = await svc.create_tag(
                project_id, global_cat.id, TagCreate(name="prod", color="emerald"), principal=ADMIN
            )
            t2 = await svc.create_tag(
                project_id, global_cat.id, TagCreate(name="stage", color="amber"), principal=ADMIN
            )

        with pytest.raises(ExtensionConflictError):
            async with db.transaction() as session:
                svc_dup = TagService(session, _now)
                svc_dup._tags.add_tag = AsyncMock(side_effect=DuplicateError("prod"))  # type: ignore[method-assign]
                await svc_dup.create_tag(project_id, global_cat.id, TagCreate(name="prod"), principal=ADMIN)

        with pytest.raises(DuplicateError):
            async with db.transaction() as session:
                await TagRepository(session).add_tag(Tag(category_id=global_cat.id, name="prod"))

        async with db.transaction() as session:
            svc = TagService(session, _now)
            projects = ProjectService(session)
            assert len(await svc.list_categories(project_id)) == 1

            a1 = await svc.assign_tag(
                project_id,
                TagAssignmentCreate(tag_id=t1.id, resource_kind="vm", resource_id=vm_id, replace_single=False),
                principal=ADMIN,
                projects=projects,
            )
            # Idempotent repeat returns existing assignment
            a1_dup = await svc.assign_tag(
                project_id,
                TagAssignmentCreate(tag_id=t1.id, resource_kind="vm", resource_id=vm_id, replace_single=False),
                principal=ADMIN,
                projects=projects,
            )
            assert a1_dup.id == a1.id

            # Conflict when replace_single=False in single-cardinality category
            with pytest.raises(ExtensionConflictError):
                await svc.assign_tag(
                    project_id,
                    TagAssignmentCreate(tag_id=t2.id, resource_kind="vm", resource_id=vm_id, replace_single=False),
                    principal=ADMIN,
                    projects=projects,
                )

            # Replacing with replace_single=True swaps t1 -> t2
            a2 = await svc.assign_tag(
                project_id,
                TagAssignmentCreate(tag_id=t2.id, resource_kind="vm", resource_id=vm_id, replace_single=True),
                principal=ADMIN,
                projects=projects,
            )
            assert len(await svc.list_assignments(project_id, resource_kind="vm", resource_id=vm_id, tag_id=t2.id)) == 1

            # Bulk action on VMs with tag t2
            target = SimpleNamespace(project_id=project_id, id=t2.id, principal=ADMIN, context=SimpleNamespace(key="k"))
            fake_exec = SimpleNamespace(
                execute=AsyncMock(
                    return_value=(
                        [TaskAccepted(vm_id=vm_id, task_id=uuid4(), task_url="/t/1", status="QUEUED", replayed=False)],
                        [],
                    )
                )
            )
            bulk_res, queued = await svc.bulk_vm_action(
                target,  # type: ignore[arg-type]
                BulkTagVmActionRequest(operation="start"),
                executor=fake_exec,  # type: ignore[arg-type]
            )
            assert bulk_res.requested_count == 1 and len(queued) == 1

            await svc.unassign_tag(project_id, a2.id, actor="op")
            with pytest.raises(InvalidRequestError):
                await svc.unassign_tag(project_id, uuid4(), actor="op")

            with pytest.raises(NotAuthorizedError):
                await svc.delete_tag(project_id, t2.id, is_platform_admin=False, actor="u")
            await svc.delete_tag(project_id, t2.id, is_platform_admin=True, actor="op")
            with pytest.raises(InvalidRequestError):
                await svc._require_tag(project_id, uuid4())

            with pytest.raises(NotAuthorizedError):
                await svc.delete_category(project_id, global_cat.id, is_platform_admin=False, actor="u")
            await svc.delete_category(project_id, global_cat.id, is_platform_admin=True, actor="op")
            with pytest.raises(InvalidRequestError):
                await svc._require_category(project_id, uuid4())
            _ = VmRef
    finally:
        await db.dispose()
