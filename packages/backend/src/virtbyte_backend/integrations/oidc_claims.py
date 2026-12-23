"""
OIDC configuration dataclasses, PKCE helpers, SSL CA trust loading, and Keycloak/AD FS claim extractors.
"""

import base64
import hashlib
import hmac
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts import VirtbyteError

__all__ = [
    "AuthorizationRequest",
    "OidcError",
    "OidcProviderConfig",
    "VerifiedIdentity",
    "check_access_token_hash",
    "check_authorized_party",
    "config_from_provider_dict",
    "config_from_settings",
    "identity_from",
    "s256_challenge",
    "ssl_context",
]


class OidcError(VirtbyteError):
    """
    Sign-in could not be completed. The message is for logs, never for users.
    """


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """
    Where to send the browser, and the secrets the callback must present again.
    """

    url: str
    state: str
    nonce: str
    verifier: str


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """
    A person the provider vouched for through a validated ID token.
    """

    issuer: str
    subject: str
    display_name: str
    expires_at: datetime
    username: str | None = None
    email: str | None = None
    groups: tuple[str, ...] = ()
    grant_platform_admin: bool = False


@dataclass(frozen=True, slots=True)
class OidcProviderConfig:
    """
    Explicit configuration for one OIDC relying party client (env or DB identity provider).
    """

    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str | None = None
    scopes: str = "openid profile"
    resource: str | None = None
    ca_pem: str | None = None
    ca_file: Path | None = None
    admin_groups: tuple[str, ...] = ()
    preset: str = "generic"


def config_from_provider_dict(config: dict[str, object], *, public_origin: str) -> OidcProviderConfig:
    """
    Build an :class:`OidcProviderConfig` from a stored ``IdentityProvider.config`` mapping.

    :param config: stored JSONB dictionary from ``identity_providers``.
    :param public_origin: control-plane public origin for the OIDC callback URI.
    :return: An :class:`OidcProviderConfig` from a stored ``IdentityProvider.config`` mapping.
    """
    raw_groups = config.get("admin_groups")
    if isinstance(raw_groups, list):
        admin_groups = tuple(str(item).strip() for item in raw_groups if isinstance(item, str) and item.strip())
    else:
        admin_groups = ()

    raw_secret = config.get("client_secret")
    raw_resource = config.get("resource")
    raw_ca = config.get("ca_pem")
    raw_scopes = config.get("scopes")
    raw_preset = config.get("preset")

    return OidcProviderConfig(
        issuer=str(config.get("issuer") or "").strip(),
        client_id=str(config.get("client_id") or "").strip(),
        redirect_uri=public_origin.rstrip("/") + "/auth/callback",
        client_secret=str(raw_secret) if isinstance(raw_secret, str) and raw_secret else None,
        scopes=str(raw_scopes).strip() if isinstance(raw_scopes, str) and raw_scopes.strip() else "openid profile",
        resource=str(raw_resource).strip() if isinstance(raw_resource, str) and raw_resource.strip() else None,
        ca_pem=str(raw_ca) if isinstance(raw_ca, str) and raw_ca.strip() else None,
        admin_groups=admin_groups,
        preset=str(raw_preset).strip() if isinstance(raw_preset, str) and raw_preset.strip() else "generic",
    )


def config_from_settings(settings: BackendSettings) -> OidcProviderConfig:
    """
    Build the env-configured primary OIDC provider configuration when ``auth_mode == 'oidc'``.

    :param settings: backend settings.
    :raises OidcError: when OIDC mode is not active.
    :return: The env-configured primary OIDC provider configuration when ``auth_mode == 'oidc'``.
    """
    if settings.auth_mode != "oidc" or not settings.oidc_issuer:
        raise OidcError("OIDC is not configured")

    admin_groups = tuple(g.strip() for g in settings.oidc_admin_groups.split(",") if g.strip())
    return OidcProviderConfig(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id or "",
        redirect_uri=settings.public_origin.rstrip("/") + "/auth/callback",
        client_secret=settings.oidc_client_secret,
        scopes=settings.oidc_scopes,
        resource=settings.oidc_resource,
        ca_file=settings.oidc_ca_file,
        admin_groups=admin_groups,
        preset=settings.oidc_preset,
    )


def ssl_context(ca_pem: str | None, ca_file: Path | None) -> ssl.SSLContext | bool:
    """
    Build an SSL context trusting an optional internal AD CS / enterprise CA certificate.

    :param ca_pem: inline PEM certificate(s), or ``None``.
    :param ca_file: path to PEM CA file, or ``None``.
    :return: An SSL context trusting an optional internal AD CS / enterprise CA certificate.
    """
    if ca_pem:
        return ssl.create_default_context(cadata=ca_pem)

    if ca_file is not None:
        return ssl.create_default_context(cafile=str(ca_file))

    return True


def s256_challenge(verifier: str) -> str:
    """
    Return the PKCE S256 challenge of ``verifier`` (RFC 7636, section 4.2).

    :param verifier: the random code verifier.
    :return: The PKCE S256 challenge of ``verifier`` (RFC 7636, section 4.2).
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def check_authorized_party(claims: dict[str, object], client_id: str) -> None:
    """
    Require ``azp`` to be this client when it is present or ``aud`` has many.

    :param claims: the validated ID token claims.
    :param client_id: this client's identifier.
    :raises OidcError: if the authorized party is another client.
    """
    audience = claims.get("aud")
    authorized_party = claims.get("azp")
    many_audiences = isinstance(audience, list) and len(audience) > 1
    if authorized_party is None and not many_audiences:
        return

    if authorized_party != client_id:
        raise OidcError("ID token was issued to another authorized party")


def check_access_token_hash(claims: dict[str, object], access_token: object) -> None:
    """
    Verify ``at_hash`` against the access token when the provider sent one.

    :param claims: the validated ID token claims.
    :param access_token: the access token from the token response.
    :raises OidcError: if the hash does not match.
    """
    expected = claims.get("at_hash")
    if expected is None:
        return

    if not isinstance(access_token, str) or not isinstance(expected, str):
        raise OidcError("at_hash cannot be checked")

    digest = hashlib.sha256(access_token.encode("ascii")).digest()
    half = base64.urlsafe_b64encode(digest[: len(digest) // 2]).rstrip(b"=").decode()
    if not hmac.compare_digest(half, expected):
        raise OidcError("access token hash mismatch")


def identity_from(
    claims: dict[str, object], issuer: str, *, admin_groups: frozenset[str] = frozenset()
) -> VerifiedIdentity:
    """
    Build the identity a validated ID token vouches for, supporting Keycloak and AD FS claims.

    :param claims: the validated ID token claims.
    :param issuer: the configured issuer.
    :param admin_groups: optional group names granting platform-admin role on sign-in.
    :return: The identity a validated ID token vouches for, supporting Keycloak and AD FS claims.
    """
    subject = str(claims["sub"])
    name = (
        claims.get("name")
        or claims.get("preferred_username")
        or claims.get("upn")
        or claims.get("unique_name")
        or claims.get("winaccountname")
        or claims.get("email")
        or subject
    )
    raw_username = (
        claims.get("preferred_username")
        or claims.get("winaccountname")
        or claims.get("unique_name")
        or claims.get("upn")
    )
    username = str(raw_username).strip()[:64] if isinstance(raw_username, str) and raw_username.strip() else None

    raw_email = claims.get("email")
    email = str(raw_email).strip()[:254] if isinstance(raw_email, str) and raw_email.strip() else None

    groups = _extract_groups(claims)
    is_admin = bool(admin_groups and any(group in admin_groups for group in groups))
    expiry = datetime.fromtimestamp(int(str(claims["exp"])), tz=UTC)

    return VerifiedIdentity(
        issuer=issuer,
        subject=subject,
        display_name=str(name)[:128],
        expires_at=expiry,
        username=username,
        email=email,
        groups=groups,
        grant_platform_admin=is_admin,
    )


def _extract_groups(claims: dict[str, object]) -> tuple[str, ...]:
    """
    Extract normalized role/group names from standard OIDC, AD FS, and Keycloak token claims.

    :param claims: validated ID token claims mapping.
    """
    found: list[str] = []
    for key in ("groups", "roles"):
        raw = claims.get(key)
        if isinstance(raw, list):
            found.extend(str(item).strip() for item in raw if isinstance(item, str) and item.strip())

    realm_access = claims.get("realm_access")
    if isinstance(realm_access, dict):
        realm_roles = realm_access.get("roles")
        if isinstance(realm_roles, list):
            found.extend(str(item).strip() for item in realm_roles if isinstance(item, str) and item.strip())

    return tuple(dict.fromkeys(found))
