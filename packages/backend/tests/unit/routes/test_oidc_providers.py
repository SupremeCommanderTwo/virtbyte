"""
Multi-provider OIDC SSO tests covering Keycloak and Microsoft AD FS flows, claims, CA trust, and mixup defense.
"""

import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fake_provider import FakeProvider
from fastapi import FastAPI, Form
from fastapi.responses import JSONResponse
from harness import ORIGIN, oidc_settings, running_backend
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from sqlalchemy import select

from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.integrations.oidc_claims import OidcProviderConfig, identity_from, ssl_context
from virtbyte_backend.models import IdentityUser

ADFS_ISSUER = "http://localhost:9001/adfs"
ADFS_CLIENT_ID = "adfs-virtbyte"


class _DispatchTransport(httpx.AsyncBaseTransport):
    """
    Routes fake HTTP calls by target host/port to Keycloak or AD FS ASGI test apps.
    """

    def __init__(self, keycloak: httpx.ASGITransport, adfs: httpx.ASGITransport) -> None:
        self._keycloak = keycloak
        self._adfs = adfs

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.port == 9001:
            return await self._adfs.handle_async_request(request)

        return await self._keycloak.handle_async_request(request)


class _FakeAdfs:
    """
    Minimal AD FS OIDC endpoint emitting ``upn``, ``email``, and ``groups`` claims and verifying ``resource``.
    """

    def __init__(self) -> None:
        self.key = RSAKey.generate_key(2048, auto_kid=True)
        self.codes: dict[str, tuple[str, dict[str, object]]] = {}
        self.authorize_queries: list[dict[str, list[str]]] = []

    def transport(self) -> httpx.ASGITransport:
        app = FastAPI()

        @app.get("/adfs/.well-known/openid-configuration")
        async def discovery() -> JSONResponse:
            return JSONResponse(
                {
                    "issuer": ADFS_ISSUER,
                    "authorization_endpoint": f"{ADFS_ISSUER}/oauth2/authorize",
                    "token_endpoint": f"{ADFS_ISSUER}/oauth2/token",
                    "jwks_uri": f"{ADFS_ISSUER}/discovery/keys",
                }
            )

        @app.get("/adfs/discovery/keys")
        async def jwks() -> JSONResponse:
            return JSONResponse(KeySet([self.key]).as_dict())

        @app.post("/adfs/oauth2/token")
        async def token(code: str = Form(), code_verifier: str = Form()) -> JSONResponse:
            issued = self.codes.pop(code, None)
            if issued is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)

            challenge, claims = issued
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            import base64

            derived = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if derived != challenge:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)

            header = {"alg": "RS256", "kid": self.key.kid}
            id_token = jwt.encode(header, claims, self.key)
            return JSONResponse({"token_type": "Bearer", "access_token": "tok", "id_token": id_token})

        return httpx.ASGITransport(app=app)

    def approve(self, authorization_url: str) -> str:
        query = parse_qs(urlsplit(authorization_url).query)
        self.authorize_queries.append(query)
        code = secrets.token_urlsafe(16)
        claims: dict[str, object] = {
            "iss": ADFS_ISSUER,
            "aud": ADFS_CLIENT_ID,
            "sub": "corp-alice-sid",
            "upn": "alice@corp.local",
            "winaccountname": "CORP\\alice",
            "email": "alice@corp.local",
            "groups": ["Domain Users", "virtbyte-admins"],
            "exp": int(time.time()) + 600,
            "iat": int(time.time()),
            "nonce": query["nonce"][0],
        }
        self.codes[code] = (query["code_challenge"][0], claims)
        return f"{query['redirect_uri'][0]}?code={code}&state={query['state'][0]}"


async def test_multi_provider_adfs_and_keycloak_oidc_flows_and_claims(database_url: str) -> None:

    keycloak = FakeProvider()
    adfs = _FakeAdfs()
    transport = _DispatchTransport(keycloak.transport(), adfs.transport())

    settings = oidc_settings(database_url)
    # Use `local` + transport test on running_backend by passing transport directly in settings helper.
    async with running_backend(settings, keycloak) as backend:
        await backend.app.state.oidc._http.aclose()
        backend.app.state.oidc_transport = transport
        backend.app.state.oidc._http = httpx.AsyncClient(transport=transport, follow_redirects=False)

        admin_browser = backend.browser()
        sso_browser = backend.browser()
        try:
            # Sign in admin via primary Keycloak provider and promote to platform_admin.
            await backend.sign_in(admin_browser, subject="kc-admin", name="KC Admin")
            admin_id = next(u.id for u in await backend.services.identity.list_users() if u.subject == "kc-admin")
            await backend.services.identity.set_user(admin_id, platform_admin=True, disabled=False, actor="test")
            await backend.sign_in(admin_browser, subject="kc-admin", name="KC Admin")
            csrf = (await admin_browser.get("/auth/session")).json()["csrf_token"]
            headers = {"x-csrf-token": csrf, "origin": ORIGIN}

            bad_ca = await admin_browser.post(
                "/api/v1/identity/providers",
                headers=headers,
                json={
                    "name": "bad-ca-idp",
                    "kind": "oidc",
                    "config": {"issuer": "https://idp.example.com/adfs", "client_id": "v", "ca_pem": "not-a-cert"},
                },
            )
            assert bad_ca.status_code == 422

            # Register Microsoft AD FS as a second OIDC provider with custom resource & admin group mapping.
            created = await admin_browser.post(
                "/api/v1/identity/providers",
                headers=headers,
                json={
                    "name": "AD FS",
                    "kind": "oidc",
                    "config": {
                        "preset": "adfs",
                        "issuer": ADFS_ISSUER,
                        "client_id": ADFS_CLIENT_ID,
                        "client_secret": "adfs-secret-value",
                        "scopes": "openid profile email",
                        "resource": "virtbyte-rp",
                        "admin_groups": ["virtbyte-admins"],
                    },
                },
            )
            assert created.status_code == 201
            assert created.json()["config"]["client_secret"] == "***"
            adfs_id = UUID(created.json()["id"])

            tested = await admin_browser.post(f"/api/v1/identity/providers/{adfs_id}/test", headers=headers)
            assert tested.status_code == 200 and tested.json()["ok"] is True

            # Unauthenticated browser sees both Primary SSO and AD FS options on /auth/session and /auth/providers.
            providers_resp = await sso_browser.get("/auth/providers")
            assert providers_resp.status_code == 200
            provider_names = [item["name"] for item in providers_resp.json()]
            assert provider_names == ["Single Sign-On", "AD FS"]

            session_unauth = (await sso_browser.get("/auth/session")).json()
            assert len(session_unauth["providers"]) == 2

            # Start AD FS login -> verify resource parameter -> finish callback -> AD FS claims applied.
            adfs_login = await sso_browser.get(f"/auth/login?provider_id={adfs_id}")
            assert adfs_login.status_code == 302
            callback = adfs.approve(adfs_login.headers["location"])
            assert adfs.authorize_queries[0]["resource"] == ["virtbyte-rp"]

            finished = await sso_browser.get(callback.removeprefix(ORIGIN))
            assert finished.status_code == 303

            adfs_session = (await sso_browser.get("/auth/session")).json()
            assert adfs_session["authenticated"] is True
            assert adfs_session["display_name"] == "alice@corp.local"
            assert adfs_session["email"] == "alice@corp.local"
            assert adfs_session["platform_admin"] is True

            # Provider mixup defense: state started for AD FS cannot be redeemed with a Keycloak code/token.
            mixup_login = await sso_browser.get(f"/auth/login?provider_id={adfs_id}")
            kc_callback = keycloak.approve(mixup_login.headers["location"], subject="evil")
            mixup_resp = await sso_browser.get(kc_callback.removeprefix(ORIGIN))
            assert mixup_resp.status_code == 400
        finally:
            await admin_browser.aclose()
            await sso_browser.aclose()

        async with backend.services.database.transaction() as session:
            users = (await session.scalars(select(IdentityUser))).all()
            assert any(u.issuer == ADFS_ISSUER and u.subject == "corp-alice-sid" for u in users)
            assert not any(u.subject == "evil" for u in users)


def test_keycloak_realm_roles_and_internal_ca_pem_support() -> None:
    # Build a valid self-signed CA cert to verify internal AD CS / Keycloak CA PEM trust loading.
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Corp Root CA")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(private_key, hashes.SHA256())
    )
    ca_pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")

    ctx = ssl_context(ca_pem, None)
    assert ctx is not True and ctx is not False

    client = OidcProvider.from_config(
        OidcProviderConfig(
            issuer="https://keycloak.corp.local/realms/virtbyte",
            client_id="virtbyte",
            redirect_uri="https://virtbyte.corp.local/auth/callback",
            ca_pem=ca_pem,
            preset="keycloak",
        )
    )
    assert client is not None

    verified = identity_from(
        {
            "sub": "kc-user-1",
            "preferred_username": "jdoe",
            "email": "jdoe@corp.local",
            "realm_access": {"roles": ["virtbyte-admins", "viewer"]},
            "exp": int(time.time()) + 300,
        },
        "https://keycloak.corp.local/realms/virtbyte",
        admin_groups=frozenset({"virtbyte-admins"}),
    )
    assert verified.display_name == "jdoe"
    assert verified.email == "jdoe@corp.local"
    assert verified.groups == ("virtbyte-admins", "viewer")
    assert verified.grant_platform_admin is True
