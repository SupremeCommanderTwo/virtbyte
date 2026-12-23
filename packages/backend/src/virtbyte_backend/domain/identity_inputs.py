"""
Identity registration and project membership facts.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

__all__ = ["MembershipAssignment", "OwnerScope", "PendingLogin", "UserIdentityInput"]


@dataclass(frozen=True, slots=True)
class UserIdentityInput:
    """
    Provider-verified identity and profile fields persisted during registration.
    """

    issuer: str
    subject: str
    display_name: str
    email: str | None = None
    grant_platform_admin: bool = False


@dataclass(frozen=True, slots=True)
class MembershipAssignment:
    """
    Project role, visibility scope and direct permission grants.
    """

    role_id: UUID | None = None
    scope: str = "all"
    permissions: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class OwnerScope:
    """
    Resource owner and project context for quota evaluation.
    """

    user_id: UUID | None
    project_id: UUID


@dataclass(frozen=True, slots=True)
class PendingLogin:
    """
    Browser-bound OIDC state and PKCE values for a pending sign-in.
    """

    state: str = field(repr=False)
    browser_token: str = field(repr=False)
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)
    provider_id: UUID | None = None
