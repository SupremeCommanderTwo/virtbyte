"""
The OpenID Connect relying party: authorization code flow with PKCE S256 for Keycloak, AD FS, and generic OIDC.
"""

import json
import ssl
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final
from urllib.parse import urlencode, urlsplit

import httpx
from authlib.common.security import generate_token
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet, KeySetSerialization
from pydantic import TypeAdapter, ValidationError

from virtbyte_backend.integrations.oidc_claims import (
    AuthorizationRequest,
    OidcError,
    OidcProviderConfig,
    VerifiedIdentity,
    check_access_token_hash,
    check_authorized_party,
    config_from_provider_dict,
    config_from_settings,
    identity_from,
    s256_challenge,
    ssl_context,
)
from virtbyte_backend.settings import BackendSettings, is_loopback_host

__all__ = [
    "AuthorizationProof",
    "AuthorizationRequest",
    "OidcError",
    "OidcProvider",
    "OidcProviderConfig",
    "VerifiedIdentity",
    "config_from_provider_dict",
]

PROVIDER_TIMEOUT_SECONDS: Final[float] = 5.0
MAX_PROVIDER_BODY_BYTES: Final[int] = 1 << 20
SIGNING_ALGORITHMS = ["RS256", "PS256", "ES256", "EdDSA"]
VERIFIER_LENGTH: Final[int] = 64
CLOCK_LEEWAY_SECONDS: Final[int] = 30


@dataclass(frozen=True, slots=True)
class AuthorizationProof:
    """
    Authorization code and PKCE/nonce proof for one sign-in.
    """

    code: str = field(repr=False)
    verifier: str = field(repr=False)
    nonce: str = field(repr=False)


class OidcProvider:
    """
    Talks to one OIDC provider (Keycloak, AD FS, or standard OIDC) on behalf of the backend.

    Every provider request has a deadline, a bounded body and no redirects.
    Discovery and the signing keys are read on each sign-in, so key rotation needs
    no restart.
    """

    def __init__(
        self,
        settings: BackendSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        config: OidcProviderConfig | None = None,
    ) -> None:
        """
        Prepare a provider client from backend settings or an explicit :class:`OidcProviderConfig`.

        :param settings: backend settings (used directly when ``config`` is ``None``).
        :param transport: replaces the network, so tests can serve a fake provider.
        :param config: optional explicit per-provider OIDC configuration.
        :raises OidcError: if required issuer or client settings are missing.
        """
        resolved = config if config is not None else config_from_settings(settings)
        if not resolved.issuer:
            raise OidcError("OIDC is not configured")

        if not resolved.client_id:
            raise OidcError("OIDC client id is missing")

        self._issuer = resolved.issuer.rstrip("/")
        self._client_id = resolved.client_id
        self._client_secret = resolved.client_secret
        self._redirect_uri = resolved.redirect_uri

        self._scopes = resolved.scopes.strip() or "openid profile"
        self._resource = resolved.resource.strip() if resolved.resource else None
        self._admin_groups = frozenset(g.strip() for g in resolved.admin_groups if g.strip())

        verify: ssl.SSLContext | bool = ssl_context(resolved.ca_pem, resolved.ca_file)
        if transport is not None:
            self._http = httpx.AsyncClient(
                transport=transport, timeout=PROVIDER_TIMEOUT_SECONDS, follow_redirects=False
            )
        else:
            self._http = httpx.AsyncClient(verify=verify, timeout=PROVIDER_TIMEOUT_SECONDS, follow_redirects=False)

    @classmethod
    def from_config(
        cls, config: OidcProviderConfig, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> OidcProvider:
        """
        Build an OIDC client directly from a provider configuration without global env OIDC settings.

        :param config: explicit provider configuration.
        :param transport: optional test transport.
        :return: An OIDC client directly from a provider configuration without global env OIDC settings.
        """
        return cls(BackendSettings(), transport=transport, config=config)

    async def check_discovery(self) -> dict[str, str]:
        """
        Fetch and validate the provider's OpenID Connect discovery document and endpoints.
        """
        return await self._discover()

    async def begin(self, *, nonce: str, state: str) -> AuthorizationRequest:
        """
        Build the authorization request for a new sign-in.

        :param nonce: random value the ID token must echo back.
        :param state: random value the callback must echo back.
        :raises OidcError: if the provider's discovery document is unusable.
        :return: The authorization request for a new sign-in.
        """
        endpoints = await self._discover()
        verifier = generate_token(VERIFIER_LENGTH)
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "scope": self._scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": s256_challenge(verifier),
            "code_challenge_method": "S256",
        }
        if self._resource:
            params["resource"] = self._resource

        query = urlencode(params)
        url = f"{endpoints['authorization_endpoint']}?{query}"
        return AuthorizationRequest(url=url, state=state, nonce=nonce, verifier=verifier)

    async def complete(
        self, proof: AuthorizationProof, now: datetime, *, issuer_override: str | None = None
    ) -> VerifiedIdentity:
        """
        Exchange an authorization code and validate the resulting ID token.

        :param proof: authorization code and previously stored PKCE verifier and nonce.
        :param now: current time for expiry checks.
        :param issuer_override: optional persisted Virtbyte user issuer key override.
        :raises OidcError: if the exchange or any validation fails.
        """
        endpoints = await self._discover()
        tokens = await self._exchange(endpoints["token_endpoint"], proof.code, proof.verifier)
        id_token = _required_string(tokens, "id_token")

        claims = await self._verify(id_token, endpoints["jwks_uri"], proof.nonce, now)
        check_access_token_hash(claims, tokens.get("access_token"))
        return identity_from(
            claims,
            issuer_override or self._issuer,
            admin_groups=self._admin_groups,
        )

    async def aclose(self) -> None:
        """
        Close the HTTP client.
        """
        await self._http.aclose()

    async def _discover(self) -> dict[str, str]:
        """
        Read and check the provider's discovery document.

        :raises OidcError: if it is unreachable, mismatched or has insecure endpoints.
        :return: And check the provider's discovery document.
        """
        url = f"{self._issuer}/.well-known/openid-configuration"
        document = await self._get_json(url)
        discovered_issuer = str(document.get("issuer") or "").rstrip("/")
        if discovered_issuer != self._issuer:
            raise OidcError("discovery issuer does not match the configured issuer")

        endpoints = {
            name: _required_string(document, name) for name in ("authorization_endpoint", "token_endpoint", "jwks_uri")
        }
        for endpoint in endpoints.values():
            _require_secure(endpoint)

        return endpoints

    async def _exchange(self, token_endpoint: str, code: str, verifier: str) -> dict[str, object]:
        """
        Redeem ``code`` at the token endpoint.

        :param token_endpoint: the provider's token endpoint.
        :param code: the authorization code.
        :param verifier: the PKCE verifier.
        :raises OidcError: if the provider refuses or answers badly.
        """
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "code_verifier": verifier,
        }
        auth = None
        if self._client_secret:
            auth = httpx.BasicAuth(self._client_id, self._client_secret)
        else:
            form["client_id"] = self._client_id

        return await self._post_form(token_endpoint, form, auth)

    async def _verify(self, id_token: str, jwks_uri: str, nonce: str, now: datetime) -> dict[str, object]:
        """
        Validate the signature and claims of an ID token.

        :param id_token: the compact JWT from the token response.
        :param jwks_uri: where the provider publishes its signing keys.
        :param nonce: the nonce this sign-in sent.
        :param now: the current time.
        :raises OidcError: if the signature or any required claim is wrong.
        """
        document = await self._get_json(jwks_uri)
        try:
            keys = KeySet.import_key_set(TypeAdapter(KeySetSerialization).validate_python(document, strict=True))
            token = jwt.decode(id_token, keys, algorithms=SIGNING_ALGORITHMS)
            registry = jwt.JWTClaimsRegistry(
                now=int(now.timestamp()),
                leeway=CLOCK_LEEWAY_SECONDS,
                iss={"essential": True, "value": self._issuer},
                aud={"essential": True, "value": self._client_id},
                sub={"essential": True},
                exp={"essential": True},
                nonce={"essential": True, "value": nonce},
            )
            registry.validate(token.claims)
        except (JoseError, ValueError, ValidationError) as error:
            raise OidcError(f"ID token rejected: {error}") from error

        check_authorized_party(token.claims, self._client_id)
        return dict(token.claims)

    async def _get_json(self, url: str) -> dict[str, object]:
        """
        GET ``url`` and decode a bounded JSON object.

        :param url: the provider URL.
        :raises OidcError: if the request fails or the body is not a small object.
        """
        _require_secure(url)
        try:
            async with self._http.stream("GET", url) as response:
                response.raise_for_status()
                return _decode_object(await _read_bounded(response))
        except httpx.HTTPError as error:
            raise OidcError(f"provider request failed: {error}") from error

    async def _post_form(self, url: str, form: dict[str, str], auth: httpx.Auth | None) -> dict[str, object]:
        """
        POST a form and decode a bounded JSON object.

        :param url: the provider URL.
        :param form: the form fields.
        :param auth: client authentication, or ``None`` for a public client.
        :raises OidcError: if the request fails or the body is not a small object.
        """
        _require_secure(url)
        try:
            async with self._http.stream("POST", url, data=form, auth=auth) as response:
                response.raise_for_status()
                return _decode_object(await _read_bounded(response))
        except httpx.HTTPError as error:
            raise OidcError(f"provider request failed: {error}") from error


async def _read_bounded(response: httpx.Response) -> bytes:
    """
    Read a response body, refusing more than the limit.

    :param response: a streaming response.
    :raises OidcError: if the body is larger than the limit.
    :return: A response body, refusing more than the limit.
    """
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > MAX_PROVIDER_BODY_BYTES:
            raise OidcError("provider response is too large")

    return bytes(body)


def _decode_object(body: bytes) -> dict[str, object]:
    """
    Decode a JSON object.

    :param body: the response body.
    :raises OidcError: if it is not a JSON object.
    """
    try:
        value = json.loads(body)
    except ValueError as error:
        raise OidcError("provider answered with invalid JSON") from error

    if not isinstance(value, dict):
        raise OidcError("provider answered with something other than an object")

    return value


def _require_secure(url: str) -> None:
    """
    Require HTTPS, except for HTTP on loopback during development.

    :param url: a provider endpoint.
    :raises OidcError: if the URL is neither.
    """
    parts = urlsplit(url)
    if parts.scheme == "https":
        return

    if parts.scheme == "http" and is_loopback_host(parts.hostname):
        return

    raise OidcError("provider endpoints must use https")


def _required_string(source: dict[str, object], name: str) -> str:
    """
    Return ``source[name]`` if it is a non-empty string.

    :param source: a decoded JSON object.
    :param name: the key to read.
    :raises OidcError: if it is missing or not a string.
    :return: ``source[name]`` if it is a non-empty string.
    """
    value = source.get(name)
    if not isinstance(value, str) or not value:
        raise OidcError(f"provider response lacks {name}")

    return value
