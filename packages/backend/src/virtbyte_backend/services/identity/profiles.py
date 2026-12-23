"""
Profile update mapping helpers and user view builders for identity management.
"""

from collections.abc import Mapping
from uuid import UUID

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.principals import Principal, ResourceScope
from virtbyte_backend.errors import UserConflictError
from virtbyte_backend.models import CustomRole, IdentityUser, ProjectMembership
from virtbyte_backend.repositories.users import MembershipGrants, UserRepository
from virtbyte_backend.schemas.identity import (
    ProjectRoleView,
    SupportedLocale,
    UserAdminUpdateRequest,
    UserProfileUpdate,
    UserProfileView,
)
from virtbyte_backend.security.passwords import hash_password

__all__ = [
    "SUPPORTED_LOCALES",
    "apply_admin_fields",
    "apply_profile_fields",
    "build_principal",
    "clean_optional",
    "describe_authority",
    "describe_membership",
    "profile_view",
    "role_views_from_principal",
    "sync_project_roles",
    "update_username_if_requested",
    "validated_locale",
]

SUPPORTED_LOCALES: frozenset[SupportedLocale] = frozenset({"en", "ru", "de", "es", "zh"})


def build_principal(
    *,
    user_id: UUID | None,
    display_name: str,
    platform_admin: bool,
    grants: MembershipGrants,
) -> Principal:
    """
    Construct a ``Principal`` from resolved ``MembershipGrants``.

    :param user_id: user UUID or ``None`` for synthetic actors.
    :param display_name: principal display label.
    :param platform_admin: platform admin flag.
    :param grants: loaded membership role IDs/names, scopes, and direct/effective permissions.
    """
    return Principal(
        user_id=user_id,
        display_name=display_name,
        platform_admin=platform_admin,
        permissions=grants.effective_permissions,
        scopes={pid: ResourceScope(scope) for pid, scope in grants.scopes.items()},
        role_ids=grants.role_ids,
        role_names=grants.role_names,
        direct_permissions=grants.direct_permissions,
    )


def role_views_from_principal(principal: Principal | None) -> list[ProjectRoleView]:
    """
    Serialize a principal's project memberships including role ID/name, scope, and permissions.

    :param principal: authenticated principal or ``None``.
    """
    if principal is None:
        return []

    project_ids = sorted(set(principal.permissions) | set(principal.role_ids))
    return [
        ProjectRoleView(
            project_id=project_id,
            role_id=principal.role_ids.get(project_id),
            role_name=principal.role_names.get(project_id),
            scope="all" if principal.scope_for(project_id) == ResourceScope.ALL else "own",
            permissions=sorted(principal.direct_permissions.get(project_id, frozenset())),
            effective_permissions=sorted(principal.project_permissions(project_id)),
        )
        for project_id in project_ids
    ]


def validated_locale(raw: str | None) -> SupportedLocale | None:
    """
    Return ``raw`` as a supported locale tag, or ``None`` if unset or unrecognized.

    :param raw: stored or candidate locale tag.
    :return: ``raw`` as a supported locale tag, or ``None`` if unset or unrecognized.
    """
    return next((locale for locale in SUPPORTED_LOCALES if locale == raw), None)


def clean_optional(value: str | None) -> str | None:
    """
    Strip surrounding whitespace from an optional string, turning blanks into ``None``.

    :param value: input string or ``None``.
    """
    if value is None:
        return None

    stripped = value.strip()
    return stripped or None


def apply_profile_fields(user: IdentityUser, body: UserProfileUpdate) -> None:
    """
    Copy validated self-profile fields onto ``user``.

    :param user: database user model.
    :param body: profile update payload.
    """
    user.display_name = body.display_name.strip()
    user.full_name = clean_optional(body.full_name)
    user.email = clean_optional(body.email)
    user.job_title = clean_optional(body.job_title)

    user.avatar_url = clean_optional(body.avatar_url)
    user.bio = clean_optional(body.bio)
    user.timezone = body.timezone.strip() or "UTC"
    if "locale" in body.model_fields_set:
        user.locale = body.locale


async def update_username_if_requested(users: UserRepository, user: IdentityUser, requested: str | None) -> None:
    """
    Update ``user.username`` when requested, rejecting collisions.

    :param users: user repository.
    :param user: target user record.
    :param requested: new username, or ``None`` to leave unchanged.
    :raises UserConflictError: if another account already holds the username.
    """
    if requested is None:
        return

    cleaned = requested.strip()
    existing = await users.find_by_username(cleaned)
    if existing is not None and existing.id != user.id:
        raise UserConflictError(f"username '{cleaned}' is already taken")

    user.username = cleaned


def apply_admin_fields(user: IdentityUser, body: UserAdminUpdateRequest) -> bool:
    """
    Apply admin-editable fields onto ``user`` and report whether authority/status changed.

    :param user: target user record.
    :param body: admin update payload.
    :return: ``True`` if ``platform_admin`` or ``disabled`` changed.
    """
    if body.display_name is not None:
        user.display_name = body.display_name.strip()

    for attr in ("full_name", "email", "job_title", "avatar_url", "bio"):
        raw = getattr(body, attr)
        if raw is not None:
            setattr(user, attr, clean_optional(raw))

    if body.timezone is not None:
        user.timezone = body.timezone.strip() or "UTC"

    if "locale" in body.model_fields_set:
        user.locale = body.locale

    if body.new_password is not None:
        user.password_hash = hash_password(body.new_password)

    authority_changed = False
    admin_changed = body.platform_admin is not None and body.platform_admin != user.platform_admin
    if admin_changed and body.platform_admin is not None:
        user.platform_admin = body.platform_admin
        authority_changed = True

    disabled_changed = body.disabled is not None and body.disabled != user.disabled
    if disabled_changed and body.disabled is not None:
        user.disabled = body.disabled
        authority_changed = True

    return authority_changed


async def sync_project_roles(users: UserRepository, user_id: UUID, requested_roles: list[ProjectRoleView]) -> None:
    """
    Replace project memberships for ``user_id`` with ``requested_roles``.

    :param users: user repository.
    :param user_id: user UUID.
    :param requested_roles: desired project role IDs, scopes, and direct user permissions.
    """
    current = await users.roles(user_id)
    desired: dict[UUID, tuple[UUID | None, str, list[str]]] = {}
    for entry in requested_roles:
        scope_val = ResourceScope(entry.scope).value
        desired[entry.project_id] = (entry.role_id, scope_val, sorted(set(entry.permissions)))

    for stale_project_id in set(current) - set(desired):
        await users.remove_role(user_id, stale_project_id)

    for project_id, (role_id, scope_val, permissions) in desired.items():
        await users.set_role(
            user_id, project_id, MembershipAssignment(role_id, scope=scope_val, permissions=permissions)
        )


def profile_view(
    user: IdentityUser,
    memberships: list[ProjectMembership],
    roles_by_id: Mapping[UUID, CustomRole] | None = None,
) -> UserProfileView:
    """
    Convert an ``IdentityUser`` row and membership rows into ``UserProfileView``.

    :param user: user model instance.
    :param memberships: project membership rows belonging to the user.
    :param roles_by_id: optional lookup mapping custom role UUIDs to ``CustomRole`` rows.
    """
    lookup = roles_by_id or {}
    project_roles: list[ProjectRoleView] = []
    for m in sorted(memberships, key=lambda row: row.project_id):
        role_row = lookup.get(m.role_id) if m.role_id is not None else None
        direct = sorted(set(m.permissions or []))
        inherited = set(role_row.permissions or []) if role_row is not None else set()
        effective = sorted(inherited | set(direct))
        project_roles.append(
            ProjectRoleView(
                project_id=m.project_id,
                role_id=m.role_id,
                role_name=role_row.name if role_row is not None else None,
                scope="own" if m.scope == "own" else "all",
                permissions=direct,
                effective_permissions=effective,
            )
        )

    return UserProfileView(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        full_name=user.full_name,
        email=user.email,
        job_title=user.job_title,
        avatar_url=user.avatar_url,
        bio=user.bio,
        timezone=user.timezone,
        locale=validated_locale(user.locale),
        platform_admin=user.platform_admin,
        disabled=user.disabled,
        issuer=user.issuer,
        project_roles=project_roles,
        created_at_unix_ms=int(user.created_at.timestamp() * 1000) if user.created_at else None,
    )


def describe_membership(role_id: UUID | None, has_permissions: bool = False) -> str:
    """
    Name a membership change for the audit log.

    :param role_id: the assigned role UUID, or ``None``.
    :param has_permissions: whether direct permissions are set when ``role_id`` is ``None``.
    """
    if role_id is None and not has_permissions:
        return "member.remove"

    return f"member.set:{role_id or 'custom'}"


def describe_authority(platform_admin: bool, disabled: bool) -> str:
    """
    Name an authority change for the audit log.

    :param platform_admin: whether the user is a platform admin afterwards.
    :param disabled: whether the user is disabled afterwards.
    """
    if disabled:
        return "user.disable"

    if platform_admin:
        return "user.promote"

    return "user.demote"
