"""
Request and response models of the identity API.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

__all__ = [
    "AuthProviderOption",
    "LocalLoginRequest",
    "ProjectRoleView",
    "SessionInfo",
    "SupportedLocale",
    "UserAdminUpdateRequest",
    "UserCreateRequest",
    "UserLocaleUpdate",
    "UserProfileUpdate",
    "UserProfileView",
]

type SupportedLocale = Literal["en", "ru", "de", "es", "zh"]


class AuthProviderOption(BaseModel):
    """
    Public sign-in button descriptor shown to unauthenticated browsers.
    """

    id: str
    name: str
    preset: str = "generic"
    login_url: str


class ProjectRoleView(BaseModel):
    """
    A user's custom RBAC role, visibility scope, and direct per-user permissions in one project.
    """

    project_id: UUID
    role_id: UUID | None = None
    role_name: str | None = None
    scope: Literal["all", "own"] = "all"
    permissions: list[str] = Field(default_factory=list, max_length=64)
    effective_permissions: list[str] = Field(default_factory=list, max_length=64)


class SessionInfo(BaseModel):
    """
    Who the browser is signed in as, and the CSRF proof it must send.
    """

    mode: str
    authenticated: bool
    display_name: str | None
    platform_admin: bool
    project_roles: list[ProjectRoleView]
    csrf_token: str | None
    user_id: UUID | None = None
    username: str | None = None
    email: str | None = None
    avatar_url: str | None = None
    locale: SupportedLocale | None = None
    can_sign_out: bool = False
    providers: list[AuthProviderOption] = Field(default_factory=list)


class LocalLoginRequest(BaseModel):
    """
    Username/email and password credentials for local browser sign-in.
    """

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class UserProfileView(BaseModel):
    """
    Full user profile, role summary, and account metadata.
    """

    id: UUID | None
    username: str | None
    display_name: str
    full_name: str | None
    email: str | None
    job_title: str | None
    avatar_url: str | None
    bio: str | None
    timezone: str
    locale: SupportedLocale | None = None
    platform_admin: bool
    disabled: bool
    issuer: str
    project_roles: list[ProjectRoleView]
    created_at_unix_ms: int | None


class UserProfileUpdate(BaseModel):
    """
    Fields a signed-in user may update on their own profile.
    """

    display_name: str = Field(min_length=1, max_length=128)
    full_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=254)
    job_title: str | None = Field(default=None, max_length=128)
    avatar_url: str | None = Field(default=None, max_length=512)
    bio: str | None = Field(default=None, max_length=1000)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    locale: SupportedLocale | None = None
    current_password: str | None = None
    new_password: str | None = Field(default=None, min_length=4, max_length=256)


class UserCreateRequest(BaseModel):
    """
    Administrator payload to create a new local user account.
    """

    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=4, max_length=256)
    full_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=254)
    job_title: str | None = Field(default=None, max_length=128)
    avatar_url: str | None = Field(default=None, max_length=512)
    bio: str | None = Field(default=None, max_length=1000)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    locale: SupportedLocale | None = None
    platform_admin: bool = False
    project_roles: list[ProjectRoleView] = Field(default_factory=list)


class UserAdminUpdateRequest(BaseModel):
    """
    Administrator payload to edit any user profile, password, status, or project memberships.
    """

    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    username: str | None = Field(default=None, min_length=1, max_length=64)
    full_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=254)
    job_title: str | None = Field(default=None, max_length=128)
    avatar_url: str | None = Field(default=None, max_length=512)
    bio: str | None = Field(default=None, max_length=1000)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    locale: SupportedLocale | None = None
    platform_admin: bool | None = None
    disabled: bool | None = None
    new_password: str | None = Field(default=None, min_length=4, max_length=256)
    project_roles: list[ProjectRoleView] | None = None


class UserLocaleUpdate(BaseModel):
    """
    Lightweight payload to update only the caller's UI language preference.
    """

    locale: SupportedLocale | None = None
