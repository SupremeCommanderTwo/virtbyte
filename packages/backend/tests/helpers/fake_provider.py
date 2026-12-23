"""
A fake OpenID Connect provider that signs real ID tokens, served in-process.
"""

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

ISSUER = "http://localhost:9000/realms/virtbyte"
CLIENT_ID = "virtbyte"


@dataclass
class IssuedCode:
    """
    What the provider remembers about an authorization code.
    """

    challenge: str
    nonce: str
    claims: dict[str, object]
    signing_key: RSAKey


@dataclass
class FakeProvider:
    """
    A provider whose behaviour tests bend through ``overrides`` and keys.
    """

    key: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048, auto_kid=True))
    other_key: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048, auto_kid=True))
    codes: dict[str, IssuedCode] = field(default_factory=dict)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    redirect_discovery: bool = False
    discovery_issuer: str = ISSUER
    oversized_jwks: bool = False

    def transport(self) -> httpx.ASGITransport:
        """
        Return a transport that serves this provider without a network.
        """
        return httpx.ASGITransport(app=self._app())

    def approve(
        self,
        authorization_url: str,
        *,
        subject: str = "alice",
        name: str = "Alice",
        sign_with_other_key: bool = False,
        overrides: dict[str, object] | None = None,
    ) -> str:
        """
        Pretend the user signed in and approved; return the callback URL.

        :param authorization_url: the URL the backend redirected the browser to.
        :param subject: the user's ``sub``.
        :param name: the user's display name.
        :param sign_with_other_key: sign with a key the JWKS does not publish.
        :param overrides: claims that replace the valid ones, for example ``aud``.
        """
        query = parse_qs(urlsplit(authorization_url).query)
        code = secrets.token_urlsafe(16)
        claims: dict[str, object] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": subject,
            "name": name,
            "exp": int(time.time()) + 600,
            "iat": int(time.time()),
            "nonce": query["nonce"][0],
        }
        claims.update(overrides or {})
        key = self.other_key if sign_with_other_key else self.key
        self.codes[code] = IssuedCode(query["code_challenge"][0], query["nonce"][0], claims, key)
        redirect_uri = query["redirect_uri"][0]
        return f"{redirect_uri}?code={code}&state={query['state'][0]}"

    def _app(self) -> FastAPI:
        """
        Build the provider application.
        """
        app = FastAPI()
        base = "/realms/virtbyte"

        @app.get(f"{base}/.well-known/openid-configuration")
        async def discovery() -> object:
            if self.redirect_discovery:
                return RedirectResponse("http://localhost:9000/elsewhere")
            return JSONResponse(
                {
                    "issuer": self.discovery_issuer,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                }
            )

        @app.get(f"{base}/jwks")
        async def jwks() -> object:
            if self.oversized_jwks:
                return JSONResponse({"keys": [], "padding": "x" * (2 << 20)})
            return JSONResponse(KeySet([self.key]).as_dict())

        @app.post(f"{base}/token")
        async def token(
            request: Request, code: str = Form(), code_verifier: str = Form(), grant_type: str = Form()
        ) -> object:
            self.token_requests.append(dict(await request.form()))  # type: ignore[arg-type]
            issued = self.codes.pop(code, None)
            if issued is None or grant_type != "authorization_code":
                raise HTTPException(400, "invalid_grant")

            digest = hashlib.sha256(code_verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if challenge != issued.challenge:
                raise HTTPException(400, "invalid_grant")

            access_token = secrets.token_urlsafe(24)
            claims = {"at_hash": _at_hash(access_token), **issued.claims}
            header = {"alg": "RS256", "kid": issued.signing_key.kid}
            id_token = jwt.encode(header, claims, issued.signing_key)
            return JSONResponse({"id_token": id_token, "access_token": access_token, "token_type": "Bearer"})

        return app


def _at_hash(access_token: str) -> str:
    """
    Return the ``at_hash`` claim for an access token.

    :param access_token: the access token.
    """
    digest = hashlib.sha256(access_token.encode()).digest()
    return base64.urlsafe_b64encode(digest[:16]).rstrip(b"=").decode()
