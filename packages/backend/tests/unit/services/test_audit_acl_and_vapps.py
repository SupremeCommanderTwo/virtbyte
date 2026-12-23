"""
Unit tests for ``AuditAclCoordinator`` and ``VappService`` + repositories.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from virtbyte_backend.db import Database
from virtbyte_backend.domain.principals import Principal, ResourceScope
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.errors import ExtensionConflictError, InvalidRequestError, ProjectNotFoundError
from virtbyte_backend.models import Cluster, IdentityUser, ManagedVm, Node, Project
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.enterprise import CustomRoleCreate, CustomRoleUpdate, ObjectPermissionCreate
from virtbyte_backend.schemas.vsphere import VappActionRequest, VappCreate, VappMemberInput, VappUpdate
from virtbyte_backend.services.enterprise.audit_acl import VALID_PERMISSIONS, AuditAclCoordinator
from virtbyte_backend.services.vapps import VappService


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_audit_acl_coordinator_roles_acls_and_exports(database_url: str) -> None:
    db = Database(database_url)
    project_id, user_id, vm_id = uuid4(), uuid4(), uuid4()
    valid_perm = sorted(VALID_PERMISSIONS)[0]

    try:
        async with db.transaction() as session:
            session.add(Project(id=project_id, name="p-acl"))
            session.add(IdentityUser(id=user_id, issuer="local", subject="alice-acl", display_name="Alice"))

        async with db.transaction() as session:
            coord = AuditAclCoordinator(
                EnterpriseRepository(session), UserRepository(session), AuditRepository(session)
            )

            # Unknown permission rejected on create and update
            with pytest.raises(InvalidRequestError, match="unknown permissions"):
                await coord.create_role(CustomRoleCreate(name="bad", permissions=["nope.perm"]), actor="op")

            role = await coord.create_role(
                CustomRoleCreate(name="custom-op", description="d", permissions=[valid_perm]), actor="op"
            )
            assert any(r.id == role.id for r in await coord.list_roles())

            with pytest.raises(InvalidRequestError, match="custom role not found"):
                await coord.update_role(uuid4(), CustomRoleUpdate(name="x", permissions=[valid_perm]), actor="op")
            with pytest.raises(InvalidRequestError, match="unknown permissions"):
                await coord.update_role(role.id, CustomRoleUpdate(name="x", permissions=["bad.perm"]), actor="op")

            updated = await coord.update_role(
                role.id, CustomRoleUpdate(name="custom-op-2", description="d2", permissions=[valid_perm]), actor="op"
            )
            assert updated.name == "custom-op-2"

            # Grant & evaluate object ACLs
            with pytest.raises(ProjectNotFoundError):
                await coord.grant_object_permission(
                    uuid4(),
                    ObjectPermissionCreate(
                        subject_user_id=user_id, resource_kind="vm", resource_id=vm_id, permissions=[valid_perm]
                    ),
                    actor="op",
                )
            with pytest.raises(InvalidRequestError, match="subject user not found"):
                await coord.grant_object_permission(
                    project_id,
                    ObjectPermissionCreate(
                        subject_user_id=uuid4(), resource_kind="vm", resource_id=vm_id, permissions=[valid_perm]
                    ),
                    actor="op",
                )
            with pytest.raises(InvalidRequestError, match="unknown permissions"):
                await coord.grant_object_permission(
                    project_id,
                    ObjectPermissionCreate(
                        subject_user_id=user_id, resource_kind="vm", resource_id=vm_id, permissions=["bad"]
                    ),
                    actor="op",
                )
            with pytest.raises(InvalidRequestError, match="specify role_id or non-empty permissions"):
                await coord.grant_object_permission(
                    project_id,
                    ObjectPermissionCreate(
                        subject_user_id=user_id, resource_kind="vm", resource_id=vm_id, permissions=[]
                    ),
                    actor="op",
                )
            with pytest.raises(InvalidRequestError, match="referenced custom role not found"):
                await coord.grant_object_permission(
                    project_id,
                    ObjectPermissionCreate(
                        subject_user_id=user_id, resource_kind="vm", resource_id=vm_id, role_id=uuid4()
                    ),
                    actor="op",
                )

            acl = await coord.grant_object_permission(
                project_id,
                ObjectPermissionCreate(
                    subject_user_id=user_id,
                    resource_kind="vm",
                    resource_id=vm_id,
                    role_id=role.id,
                    permissions=[valid_perm],
                ),
                actor="op",
            )
            assert len(await coord.list_object_permissions(project_id, resource_kind="vm", resource_id=vm_id)) == 1

            member = Principal(
                user_id=user_id,
                display_name="Alice",
                platform_admin=False,
                permissions={project_id: frozenset()},
                scopes={project_id: ResourceScope.ALL},
            )
            admin = Principal(user_id=None, display_name="admin", platform_admin=True)
            res_ref = ResourceRef(project_id, "vm", vm_id)
            assert await coord.has_object_permission(admin, res_ref, ResourcePermission(valid_perm)) is True
            assert await coord.has_object_permission(member, res_ref, ResourcePermission(valid_perm)) is True
            assert await coord._user_acl_permissions(None, project_id, "vm", vm_id) == ([], [])

            # Audit exports
            records = await coord.export_audit(project_id=project_id)
            assert records
            all_records = await coord.export_audit(limit=50)
            assert all_records
            csv_text = await coord.export_audit_csv(limit=50)
            assert "identity.object_acl.grant" in csv_text

            await coord.revoke_object_permission(project_id, acl.id, actor="op")
            with pytest.raises(InvalidRequestError, match="not found"):
                await coord.revoke_object_permission(project_id, uuid4(), actor="op")

            await coord.delete_role(role.id, actor="op")
            with pytest.raises(InvalidRequestError, match="custom role not found"):
                await coord.delete_role(uuid4(), actor="op")
    finally:
        await db.dispose()


async def test_vapp_service_lifecycle(database_url: str) -> None:
    db = Database(database_url)
    cluster_id, node_id, project_id, vm1, vm2 = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-vapp"))
            session.add(Project(id=project_id, name="p-vapp"))
            await session.flush()
            session.add(
                Node(
                    id=node_id,
                    cluster_id=cluster_id,
                    name="n-vapp",
                    endpoint="https://10.0.0.9:8443",
                    certificate_sha256=b"v" * 32,
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedVm(
                        id=vm1,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="web",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                    ManagedVm(
                        id=vm2,
                        project_id=project_id,
                        node_id=node_id,
                        libvirt_uuid=uuid4(),
                        name="db",
                        vcpus=1,
                        memory_bytes=512 << 20,
                        adopted=True,
                        origin="provisioned",
                    ),
                ]
            )

        async with db.transaction() as session:
            svc = VappService(session, _now)
            vapp = await svc.create_vapp(
                project_id,
                VappCreate(
                    name="app-stack",
                    description="2-tier",
                    members=[VappMemberInput(vm_id=vm1, boot_order=1), VappMemberInput(vm_id=vm2, boot_order=2)],
                ),
                actor="op",
                owner_user_id=None,
            )
            assert len(await svc.list_vapps(project_id)) == 1

            with pytest.raises(InvalidRequestError, match="at most once"):
                await svc.create_vapp(
                    project_id,
                    VappCreate(name="dup-mem", members=[VappMemberInput(vm_id=vm1), VappMemberInput(vm_id=vm1)]),
                    actor="op",
                    owner_user_id=None,
                )
            with pytest.raises(InvalidRequestError, match="unknown or deleted"):
                await svc.create_vapp(
                    project_id,
                    VappCreate(name="bad-vm", members=[VappMemberInput(vm_id=uuid4())]),
                    actor="op",
                    owner_user_id=None,
                )

            updated = await svc.update_vapp(
                project_id,
                vapp.id,
                VappUpdate(
                    name="app-stack-2",
                    description="updated",
                    shutdown_action="poweroff",
                    members=[VappMemberInput(vm_id=vm2, boot_order=1)],
                ),
                actor="op",
            )
            assert updated.name == "app-stack-2" and len(updated.members) == 1

            plan = await svc.preview_plan(project_id, vapp.id, direction="start")
            assert len(plan) == 1

            target: Any = SimpleNamespace(
                project_id=project_id,
                id=vapp.id,
                principal=Principal(user_id=None, display_name="op", platform_admin=True),
                context=SimpleNamespace(actor="op", key="vapp-k"),
            )
            fake_exec = SimpleNamespace(
                execute=AsyncMock(
                    return_value=(
                        [TaskAccepted(vm_id=vm2, task_id=uuid4(), task_url="/t/1", status="QUEUED", replayed=False)],
                        [],
                    )
                )
            )
            exec_res, queued = await svc.execute_action(
                target,
                direction="start",
                body=VappActionRequest(),
                executor=fake_exec,  # type: ignore[arg-type]
            )
            assert len(queued) == 1 and exec_res.vapp_id == vapp.id

            await svc.delete_vapp(project_id, vapp.id, actor="op")
            with pytest.raises(InvalidRequestError, match="vApp not found"):
                await svc.get_vapp(project_id, vapp.id)

        _ = ExtensionConflictError
    finally:
        await db.dispose()
