"""
Self-service user profile and platform administrator user management endpoints.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_identity_admin_service,
    get_identity_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.permissions import PERMISSION_DESCRIPTORS
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.role_defaults import ROLE_PRESETS
from virtbyte_backend.schemas.enterprise import CustomRoleCreate, CustomRoleUpdate, CustomRoleView
from virtbyte_backend.schemas.identity import (
    UserAdminUpdateRequest,
    UserCreateRequest,
    UserLocaleUpdate,
    UserProfileUpdate,
    UserProfileView,
)
from virtbyte_backend.schemas.permissions import PermissionCatalogView, PermissionDescriptorView, RolePresetView
from virtbyte_backend.services.enterprise import IdentityAdminService
from virtbyte_backend.services.identity import IdentityService

__all__ = ["users_router"]

users_router = APIRouter(prefix="/api/v1", tags=["users"])


@users_router.get("/profile")
async def read_profile(
    principal: Annotated[Principal, Depends(current_principal)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> UserProfileView:
    """
    Return the signed-in caller's full user profile and roles.

    :param principal: authenticated caller.
    :param identity: identity service.
    :return: The signed-in caller's full user profile and roles.
    """
    return await identity.get_profile(principal)


@users_router.patch("/profile", dependencies=[Depends(require_csrf)])
async def update_profile(
    body: UserProfileUpdate,
    principal: Annotated[Principal, Depends(current_principal)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> UserProfileView:
    """
    Edit profile metadata and optional password for the signed-in caller.

    :param body: profile fields and optional password update.
    :param principal: authenticated caller.
    :param identity: identity service.
    """
    return await identity.update_self_profile(principal.user_id, body, actor=principal.actor)


@users_router.patch("/profile/locale", dependencies=[Depends(require_csrf)])
async def update_profile_locale(
    body: UserLocaleUpdate,
    principal: Annotated[Principal, Depends(current_principal)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> UserLocaleUpdate:
    """
    Save the signed-in caller's preferred UI language.

    :param body: locale preference payload.
    :param principal: authenticated caller.
    :param identity: identity service.
    """
    return await identity.update_self_locale(principal.user_id, body.locale, actor=principal.actor)


@users_router.get("/identity/permissions", dependencies=[Depends(current_principal)])
async def list_permission_catalog() -> PermissionCatalogView:
    """
    Return the categorized RBAC permission catalog and recommended role presets.

    :return: The categorized RBAC permission catalog and recommended role presets.
    """
    return PermissionCatalogView(
        permissions=[
            PermissionDescriptorView(
                key=item.key, label=item.label, category=item.category, description=item.description
            )
            for item in PERMISSION_DESCRIPTORS
        ],
        presets=[
            RolePresetView(
                key=preset.key,
                label=preset.label,
                description=preset.description,
                permissions=list(preset.permissions),
            )
            for preset in ROLE_PRESETS
        ],
    )


@users_router.get("/identity/users", dependencies=[Depends(platform_admin)])
async def list_users(
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> list[UserProfileView]:
    """
    List all user accounts and their project role assignments; platform admins only.

    :param identity: identity service.
    :return: All user accounts and their project role assignments; platform admins only.
    """
    return await identity.list_user_profiles()


@users_router.post("/identity/users", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_user(
    body: UserCreateRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> UserProfileView:
    """
    Create a local user account with password and initial project memberships; platform admins only.

    :param body: new user details and roles.
    :param principal: acting platform admin.
    :param identity: identity service.
    """
    return await identity.create_local_user(body, actor=principal.actor)


@users_router.patch("/identity/users/{user_id}", dependencies=[Depends(require_csrf)])
async def admin_update_user(
    user_id: UUID,
    body: UserAdminUpdateRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> UserProfileView:
    """
    Update any user's profile, password, authority, disabled state, or project roles; platform admins only.

    :param user_id: user UUID.
    :param body: user updates.
    :param principal: acting platform admin.
    :param identity: identity service.
    """
    return await identity.admin_update_user(user_id, body, actor=principal.actor)


@users_router.delete(
    "/identity/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def delete_user(
    user_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
) -> None:
    """
    Delete a user account; platform admins only.

    :param user_id: target user UUID.
    :param principal: acting platform admin.
    :param identity: identity service.
    """
    await identity.delete_user(user_id, acting_user_id=principal.user_id, actor=principal.actor)


@users_router.get("/identity/roles", dependencies=[Depends(current_principal)])
async def list_custom_roles(
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> list[CustomRoleView]:
    """
    List custom RBAC roles.

    :param svc: enterprise identity service.
    :return: The list of custom RBAC roles.
    """
    return await svc.list_roles()


@users_router.post("/identity/roles", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_custom_role(
    body: CustomRoleCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> CustomRoleView:
    """
    Create a custom RBAC role; platform admins only.

    :param body: role name and granted permissions.
    :param principal: acting platform admin.
    :param svc: enterprise identity service.
    """
    return await svc.create_role(body, actor=principal.actor)


@users_router.put("/identity/roles/{role_id}", dependencies=[Depends(require_csrf)])
async def update_custom_role(
    role_id: UUID,
    body: CustomRoleUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> CustomRoleView:
    """
    Update a custom RBAC role's name, description, and permissions; platform admins only.

    :param role_id: custom role UUID.
    :param body: updated role definition.
    :param principal: acting platform admin.
    :param svc: enterprise identity service.
    """
    return await svc.update_role(role_id, body, actor=principal.actor)


@users_router.delete(
    "/identity/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def delete_custom_role(
    role_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> None:
    """
    Delete a custom RBAC role; platform admins only.

    :param role_id: custom role UUID.
    :param principal: acting platform admin.
    :param svc: enterprise identity service.
    """
    await svc.delete_role(role_id, actor=principal.actor)
