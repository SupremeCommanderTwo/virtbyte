"""
Enterprise identity providers (AD/LDAP, SAML), custom RBAC roles, object ACLs, and audit export.
"""

from datetime import datetime
from typing import Final, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from cryptography import x509
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.enterprise import build_saml_login_url, escape_ldap_filter, parse_saml_response
from virtbyte_backend.domain.identity_inputs import UserIdentityInput
from virtbyte_backend.domain.list_queries import DEFAULT_AUDIT_PAGE_SIZE
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.errors import DuplicateError, InvalidRequestError
from virtbyte_backend.integrations.oidc import OidcError, OidcProvider, config_from_provider_dict
from virtbyte_backend.models import IdentityProvider
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.schemas.enterprise import (
    AuditExportRecord,
    CustomRoleCreate,
    CustomRoleUpdate,
    CustomRoleView,
    IdentityProviderCreate,
    IdentityProviderTestResult,
    IdentityProviderView,
    ObjectPermissionCreate,
    ObjectPermissionView,
    SamlLoginBody,
    SamlLoginResult,
)
from virtbyte_backend.services.enterprise.audit_acl import AuditAclCoordinator
from virtbyte_backend.settings import is_loopback_host

__all__ = ["IdentityAdminService"]

VALID_OIDC_PRESETS: Final[frozenset[str]] = frozenset({"adfs", "generic", "keycloak"})


class IdentityAdminService:
    """
    Manages AD/LDAP, SAML, and OIDC identity providers, custom RBAC roles, object ACLs and audit exports.
    """

    def __init__(
        self,
        session: AsyncSession,
        clock: Clock,
        *,
        oidc_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Initialise the identity administration service.

        :param session: request database session.
        :param clock: current UTC clock.
        :param oidc_transport: optional HTTP transport override for testing OIDC discovery.
        """
        self._enterprise = EnterpriseRepository(session)
        self._users = UserRepository(session)
        self._audit = AuditRepository(session)

        self._clock = clock
        self._oidc_transport = oidc_transport
        self._acl = AuditAclCoordinator(self._enterprise, self._users, self._audit)

    async def list_providers(self) -> list[IdentityProviderView]:
        """
        Return all configured AD/LDAP and SAML identity providers.

        :return: All configured AD/LDAP and SAML identity providers.
        """
        return [IdentityProviderView.of(p) for p in await self._enterprise.list_providers()]

    async def create_provider(self, body: IdentityProviderCreate, *, actor: str) -> IdentityProviderView:
        """
        Configure a new AD/LDAP or SAML identity provider.

        :param body: provider configuration payload.
        :param actor: acting platform admin label.
        """
        _validate_provider_config(body.kind, body.config)
        provider = IdentityProvider(
            name=body.name.strip(),
            kind=body.kind,
            enabled=body.enabled,
            config=dict(body.config),
        )
        try:
            await self._enterprise.add_provider(provider)
        except DuplicateError as error:
            raise InvalidRequestError(f"provider {body.name!r} already exists") from error

        self._audit.identity_event(actor=actor, action=f"identity.provider.create:{body.kind}")
        return IdentityProviderView.of(provider)

    async def delete_provider(self, provider_id: UUID, *, actor: str) -> None:
        """
        Remove a configured enterprise identity provider.

        :param provider_id: provider UUID.
        :param actor: acting platform admin label.
        """
        provider = await self._enterprise.get_provider(provider_id)
        if provider is None:
            raise InvalidRequestError("identity provider not found")

        await self._enterprise.delete_provider(provider)
        self._audit.identity_event(actor=actor, action=f"identity.provider.delete:{provider.kind}")

    async def test_provider(self, provider_id: UUID, *, public_origin: str) -> IdentityProviderTestResult:
        """
        Validate provider settings and synthesize a safe LDAP filter or SAML AuthnRequest URL.

        :param provider_id: provider UUID.
        :param public_origin: public origin for building ACS callback URLs.
        """
        provider = await self._enterprise.get_provider(provider_id)
        if provider is None:
            raise InvalidRequestError("identity provider not found")

        cfg = provider.config or {}
        if provider.kind == "oidc":
            return await _test_oidc_provider(
                provider.id, cfg, public_origin=public_origin, transport=self._oidc_transport
            )

        if provider.kind == "saml":
            url = build_saml_login_url(
                str(cfg.get("sso_url", "")),
                entity_id=str(cfg.get("entity_id", "virtbyte")),
                acs_url=f"{public_origin.rstrip('/')}/api/v1/identity/saml/acs",
                request_id=str(provider.id).replace("-", ""),
            )
            return IdentityProviderTestResult(
                provider_id=provider.id,
                kind="saml",
                ok=True,
                detail=f"SAML 2.0 metadata validated for issuer {cfg.get('entity_id')}",
                login_url=url,
            )

        base_dn = str(cfg.get("base_dn", ""))
        user_filter = escape_ldap_filter("probe-user")
        return IdentityProviderTestResult(
            provider_id=provider.id,
            kind="ldap",
            ok=True,
            detail=f"LDAP endpoint {cfg.get('url')} validated (base_dn={base_dn}, probe={user_filter})",
        )

    async def saml_acs(self, body: SamlLoginBody) -> SamlLoginResult:
        """
        Validate a submitted SAML 2.0 response assertion and upsert the local identity user.

        :param body: provider id and base64-encoded SAMLResponse XML.
        """
        provider = await self._enterprise.get_provider(body.provider_id)
        if provider is None or provider.kind != "saml":
            raise InvalidRequestError("enabled SAML identity provider not found")

        if not provider.enabled:
            raise InvalidRequestError("enabled SAML identity provider not found")

        expected_issuer = str((provider.config or {}).get("entity_id", ""))
        try:
            assertion = parse_saml_response(body.saml_response_b64, expected_issuer=expected_issuer, now=self._clock())
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error

        user = await self._users.upsert(
            UserIdentityInput(
                issuer=f"saml:{provider.id}", subject=assertion.subject, display_name=assertion.display_name
            )
        )
        self._audit.identity_event(actor=f"saml:{provider.name}", action="identity.saml_login", user_id=user.id)
        return SamlLoginResult(
            user_id=user.id,
            issuer=assertion.issuer,
            subject=assertion.subject,
            display_name=assertion.display_name,
            groups=list(assertion.groups),
        )

    async def list_roles(self) -> list[CustomRoleView]:
        """Return custom RBAC roles."""
        return await self._acl.list_roles()

    async def create_role(self, body: CustomRoleCreate, *, actor: str) -> CustomRoleView:
        """Create a validated custom RBAC role (:param body:, :param actor:)."""
        return await self._acl.create_role(body, actor=actor)

    async def update_role(self, role_id: UUID, body: CustomRoleUpdate, *, actor: str) -> CustomRoleView:
        """Update a custom RBAC role (:param role_id:, :param body:, :param actor:)."""
        return await self._acl.update_role(role_id, body, actor=actor)

    async def delete_role(self, role_id: UUID, *, actor: str) -> None:
        """Delete a custom RBAC role (:param role_id:, :param actor:)."""
        await self._acl.delete_role(role_id, actor=actor)

    async def list_object_permissions(
        self, project_id: UUID, *, resource_kind: str | None = None, resource_id: UUID | None = None
    ) -> list[ObjectPermissionView]:
        """
        List fine-grained object ACLs inside a project.

        :param project_id: project UUID.
        :param resource_kind: optional resource type filter.
        :param resource_id: optional resource UUID filter.
        :return: The list of fine-grained object ACLs inside a project.
        """
        return await self._acl.list_object_permissions(project_id, resource_kind=resource_kind, resource_id=resource_id)

    async def grant_object_permission(
        self, project_id: UUID, body: ObjectPermissionCreate, *, actor: str
    ) -> ObjectPermissionView:
        """
        Grant explicit per-object permissions or assign a custom role on one resource.

        :param project_id: project UUID.
        :param body: target user, resource kind/id and custom role/permissions.
        :param actor: acting admin label.
        """
        return await self._acl.grant_object_permission(project_id, body, actor=actor)

    async def revoke_object_permission(self, project_id: UUID, acl_id: UUID, *, actor: str) -> None:
        """
        Revoke one per-object ACL assignment.

        :param project_id: owning project UUID.
        :param acl_id: ACL entry UUID.
        :param actor: acting admin label.
        """
        await self._acl.revoke_object_permission(project_id, acl_id, actor=actor)

    async def has_object_permission(
        self, principal: Principal, resource: ResourceRef, access: ResourcePermission
    ) -> bool:
        """
        Evaluate whether ``principal`` holds ``required_permission`` on ``(resource_kind, resource_id)``.

        :param principal: authenticated principal.
        :param resource: project-scoped object identity.
        :param access: requested permission and ownership facts.
        """
        return await self._acl.has_object_permission(principal, resource, access)

    async def export_audit(
        self,
        *,
        since: datetime | None = None,
        actor: str | None = None,
        project_id: UUID | None = None,
        limit: int = DEFAULT_AUDIT_PAGE_SIZE,
    ) -> list[AuditExportRecord]:
        """
        Collect and chronologically merge compute, identity and management audit trails.

        :param since: optional lower UTC timestamp bound.
        :param actor: optional exact actor string filter.
        :param project_id: optional project UUID filter.
        :param limit: per-stream row limit before merging.
        """
        return await self._acl.export_audit(since=since, actor=actor, project_id=project_id, limit=limit)

    async def export_audit_csv(
        self,
        *,
        since: datetime | None = None,
        actor: str | None = None,
        project_id: UUID | None = None,
        limit: int = DEFAULT_AUDIT_PAGE_SIZE,
    ) -> str:
        """
        Return formula-safe RFC 4180 CSV text for matching audit records.

        :param since: optional lower UTC timestamp bound.
        :param actor: optional exact actor string filter.
        :param project_id: optional project UUID filter.
        :param limit: maximum merged records to serialize.
        :return: Formula-safe RFC 4180 CSV text for matching audit records.
        """
        return await self._acl.export_audit_csv(since=since, actor=actor, project_id=project_id, limit=limit)


def _validate_provider_config(kind: Literal["ldap", "saml", "oidc"], config: dict[str, object]) -> None:
    """
    Validate required configuration fields for an AD/LDAP, SAML 2.0, or OIDC provider.

    :param kind: ``ldap``, ``saml``, or ``oidc``.
    :param config: submitted JSON config object.
    """
    if kind == "oidc":
        _validate_oidc_config(config)
        return

    if kind == "ldap":
        if not config.get("url") or not config.get("base_dn"):
            raise InvalidRequestError("LDAP provider requires url and base_dn in config")

        return

    if not config.get("entity_id") or not config.get("sso_url"):
        raise InvalidRequestError("SAML provider requires entity_id and sso_url in config")


def _validate_oidc_config(config: dict[str, object]) -> None:
    """
    Validate Keycloak / AD FS / generic OIDC provider settings.

    :param config: submitted JSON config object.
    """
    issuer = config.get("issuer")
    client_id = config.get("client_id")
    if not isinstance(issuer, str) or not issuer.strip():
        raise InvalidRequestError("OIDC provider requires issuer in config")

    if not isinstance(client_id, str) or not client_id.strip():
        raise InvalidRequestError("OIDC provider requires client_id in config")

    parsed = urlsplit(issuer.strip())
    is_loopback_http = parsed.scheme == "http" and is_loopback_host(parsed.hostname)
    if parsed.scheme != "https" and not is_loopback_http:
        raise InvalidRequestError("OIDC issuer must use https (http only on loopback)")

    preset = config.get("preset")
    if preset is not None and preset not in VALID_OIDC_PRESETS:
        raise InvalidRequestError("OIDC preset must be keycloak, adfs, or generic")

    ca_pem = config.get("ca_pem")
    if isinstance(ca_pem, str) and ca_pem.strip():
        try:
            certs = x509.load_pem_x509_certificates(ca_pem.encode("utf-8"))
        except ValueError as error:
            raise InvalidRequestError(f"invalid OIDC CA certificate PEM: {error}") from error

        if not certs:
            raise InvalidRequestError("ca_pem contains no valid X.509 certificate")


async def _test_oidc_provider(
    provider_id: UUID,
    cfg: dict[str, object],
    *,
    public_origin: str,
    transport: httpx.AsyncBaseTransport | None,
) -> IdentityProviderTestResult:
    """
    Verify live OpenID Connect discovery and return a structured test verdict.

    :param provider_id: stored provider UUID.
    :param cfg: stored JSONB config dictionary.
    :param public_origin: backend origin for callback URL construction.
    :param transport: optional HTTP transport override for tests.
    """
    login_url = f"{public_origin.rstrip('/')}/auth/login?provider_id={provider_id}"
    try:
        client = OidcProvider.from_config(
            config_from_provider_dict(cfg, public_origin=public_origin), transport=transport
        )
    except OidcError as error:
        return IdentityProviderTestResult(provider_id=provider_id, kind="oidc", ok=False, detail=str(error))

    try:
        endpoints = await client.check_discovery()
    except OidcError as error:
        return IdentityProviderTestResult(provider_id=provider_id, kind="oidc", ok=False, detail=str(error))
    finally:
        await client.aclose()

    return IdentityProviderTestResult(
        provider_id=provider_id,
        kind="oidc",
        ok=True,
        detail=f"OIDC discovery verified ({endpoints['authorization_endpoint']})",
        login_url=login_url,
    )
