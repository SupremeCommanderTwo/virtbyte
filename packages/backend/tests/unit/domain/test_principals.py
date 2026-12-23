"""
What each role may do.
"""

from uuid import UUID, uuid4

import pytest

from virtbyte_backend.domain.principals import LOCAL_OPERATOR, Permission, Principal, ResourceScope
from virtbyte_backend.domain.role_defaults import (
    DEFAULT_CUSTOM_ROLES,
    ROLE_OPERATOR_ID,
    ROLE_PROJECT_ADMIN_ID,
    ROLE_VIEWER_ID,
)

ROLE_PERMS: dict[UUID, frozenset[str]] = {
    role_id: frozenset(perms) for role_id, _name, _desc, perms in DEFAULT_CUSTOM_ROLES
}


def principal(role_id: UUID, project: UUID, *, scope: ResourceScope = ResourceScope.ALL) -> Principal:
    """
    Build a sample project principal for domain authorization tests.

    :param role_id: default role UUID to grant.
    :param project: project UUID.
    :param scope: visibility scope in ``project``.
    """
    return Principal(
        uuid4(),
        "p",
        False,
        permissions={project: ROLE_PERMS[role_id]},
        scopes={project: scope},
        role_ids={project: role_id},
    )


@pytest.mark.parametrize(
    ("role_id", "permission", "allowed"),
    [
        (ROLE_VIEWER_ID, Permission.VIEW, True),
        (ROLE_VIEWER_ID, Permission.OPERATE, False),
        (ROLE_OPERATOR_ID, Permission.OPERATE, True),
        (ROLE_PROJECT_ADMIN_ID, Permission.OPERATE, True),
    ],
)
def test_roles_grant_their_permissions(role_id: UUID, permission: Permission, allowed: bool) -> None:
    """
    Verify coarse view/operate capability checks reflect custom role permissions.

    :param role_id: default role UUID.
    :param permission: coarse permission tier to check.
    :param allowed: expected result.
    """
    project = uuid4()

    assert principal(role_id, project).can(project, permission) is allowed


def test_a_role_does_not_reach_other_projects() -> None:
    """
    Verify grants in one project do not grant access in another project.
    """
    assert not principal(ROLE_OPERATOR_ID, uuid4()).can(uuid4(), Permission.VIEW)


def test_member_manage_capability_forces_all_scope() -> None:
    """
    Verify members with ``member.manage`` always resolve to ``all`` visibility scope.
    """
    project = uuid4()
    admin = principal(ROLE_PROJECT_ADMIN_ID, project, scope=ResourceScope.OWN)

    assert admin.scope_for(project) == ResourceScope.ALL
    assert not admin.is_scoped_to_own(project)


def test_platform_admins_and_the_local_operator_can_do_everything() -> None:
    """
    Verify platform admins and local-operator bypass project permission checks.
    """
    assert LOCAL_OPERATOR.can(uuid4(), Permission.OPERATE)
    assert LOCAL_OPERATOR.actor == "local-operator"
    assert Principal(uuid4(), "a", True).can(uuid4(), Permission.OPERATE)
