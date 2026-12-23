"""
Browser sign-in through primary env OIDC or database-configured Keycloak / AD FS OIDC providers.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Final
from uuid import UUID

import httpx
from authlib.common.security import generate_token
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.identity_inputs import PendingLogin, UserIdentityInput
from virtbyte_backend.errors import (
    LoginCapacityError,
    SignInDisabledError,
    SignInFailedError,
    SignInUnavailableError,
    UserDisabledError,
)
from virtbyte_backend.integrations.oidc import (
    AuthorizationProof,
    OidcError,
    OidcProvider,
    VerifiedIdentity,
    config_from_provider_dict,
)
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.schemas.identity import AuthProviderOption
from virtbyte_backend.security.tokens import new_token
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.settings import SESSION_LIFETIME_SECONDS, BackendSettings

__all__ = ["SignInOptions", "SignInService", "StartedSignIn"]

STATE_LENGTH: Final[int] = 48


@dataclass(frozen=True, slots=True)
class StartedSignIn:
    """
    Where to send the browser, and the secret that binds the sign-in to it.
    """

    url: str
    browser_token: str


@dataclass(frozen=True, slots=True)
class SignInOptions:
    """
    Primary OIDC provider and configuration for resolving additional providers.
    """

    oidc: OidcProvider | None
    settings: BackendSettings | None = None
    transport: httpx.AsyncBaseTransport | None = None


class SignInService:
    """
    Starts and finishes OIDC sign-ins across env-configured and DB-configured providers.
    """

    def __init__(
        self,
        identity: IdentityService,
        options: SignInOptions,
        clock: Clock,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        """
        Create the service.

        :param identity: remembers pending sign-ins and opens sessions.
        :param options: primary OIDC provider and provider resolution configuration.
        :param clock: the source of the current time.
        :param session: optional DB session for loading DB-configured OIDC providers.
        """
        self._identity = identity
        self._oidc = options.oidc
        self._clock = clock

        self._enterprise = EnterpriseRepository(session) if session is not None else None
        self._settings = options.settings
        self._oidc_transport = options.transport

    async def list_auth_options(self) -> list[AuthProviderOption]:
        """
        List public SSO sign-in options available on the login screen.

        :return: The list of public SSO sign-in options available on the login screen.
        """
        options: list[AuthProviderOption] = []
        if self._oidc is not None:
            default_name = self._settings.oidc_display_name if self._settings else "Single Sign-On"
            default_preset = self._settings.oidc_preset if self._settings else "generic"
            options.append(
                AuthProviderOption(
                    id="default",
                    name=default_name,
                    preset=default_preset,
                    login_url="/auth/login",
                )
            )

        if self._enterprise is None:
            return options

        rows = await self._enterprise.list_providers()
        for row in rows:
            if row.kind != "oidc" or not row.enabled:
                continue

            preset = str((row.config or {}).get("preset") or "generic")
            options.append(
                AuthProviderOption(
                    id=str(row.id),
                    name=row.name,
                    preset=preset,
                    login_url=f"/auth/login?provider_id={row.id}",
                )
            )

        return options

    async def begin(self, *, provider_id: UUID | None = None) -> StartedSignIn:
        """
        Start a sign-in at either the primary env OIDC provider or ``provider_id``.

        :param provider_id: optional DB ``identity_providers`` UUID.
        :raises SignInDisabledError: when OIDC is disabled or ``provider_id`` is missing/disabled.
        :raises SignInUnavailableError: if discovery fails or too many sign-ins are pending.
        """
        provider, owns_client = await self._resolve_provider(provider_id, error_cls=SignInDisabledError)
        state, nonce, browser_token = generate_token(STATE_LENGTH), new_token(), new_token()

        try:
            with _failing_as(SignInUnavailableError, OidcError, LoginCapacityError):
                request = await provider.begin(nonce=nonce, state=state)
                await self._identity.start_login(
                    PendingLogin(state, browser_token, nonce, request.verifier, provider_id),
                )
        finally:
            if owns_client:
                await provider.aclose()

        return StartedSignIn(request.url, browser_token)

    async def finish(self, *, code: str, state: str, browser_token: str | None) -> str:
        """
        Finish a sign-in this browser started, and open its session.

        :param code: the authorization code from the provider.
        :param state: the ``state`` value from the provider.
        :param browser_token: the secret in the browser's login cookie, if it sent one.
        :return: the new session token.
        :raises SignInFailedError: for any failure; the cause is deliberately not given.
        """
        if not browser_token or not code:
            raise SignInFailedError("incomplete callback")

        if not state:
            raise SignInFailedError("incomplete callback")

        pending = await self._identity.consume_login(state=state, browser_token=browser_token)
        if pending is None:
            raise SignInFailedError("unknown sign-in")

        provider, owns_client = await self._resolve_provider(pending.provider_id, error_cls=SignInFailedError)
        session_token = new_token()
        try:
            with _failing_as(SignInFailedError, OidcError, UserDisabledError):
                verified = await provider.complete(
                    AuthorizationProof(code, pending.pkce_verifier, pending.nonce), self._clock()
                )
                await self._open_session(verified, session_token)
        finally:
            if owns_client:
                await provider.aclose()

        return session_token

    async def _resolve_provider(
        self, provider_id: UUID | None, *, error_cls: type[Exception]
    ) -> tuple[OidcProvider, bool]:
        """
        Return ``(provider_client, should_close)`` for ``provider_id`` or primary env OIDC.

        :param provider_id: optional DB provider UUID.
        :param error_cls: exception class raised when provider is absent or disabled.
        :return: ``(provider_client, should_close)`` for ``provider_id`` or primary env OIDC.
        """
        if provider_id is None:
            if self._oidc is None:
                raise error_cls("OIDC is disabled")

            return self._oidc, False

        if self._enterprise is None or self._settings is None:
            raise error_cls("configured OIDC providers are unavailable")

        row = await self._enterprise.get_provider(provider_id)
        if row is None:
            raise error_cls("enabled OIDC identity provider not found")

        is_usable = row.kind == "oidc" and row.enabled
        if not is_usable:
            raise error_cls("enabled OIDC identity provider not found")

        cfg = config_from_provider_dict(row.config or {}, public_origin=self._settings.public_origin)
        try:
            return OidcProvider.from_config(cfg, transport=self._oidc_transport), True
        except OidcError as error:
            raise error_cls("invalid OIDC provider configuration") from error

    async def _open_session(self, verified: VerifiedIdentity, token: str) -> None:
        """
        Register the verified user and start their session.

        The session ends with the ID token or after eight hours, whichever is first.

        :param verified: the identity the provider vouched for.
        :param token: the new session token.
        :raises UserDisabledError: if the user is disabled.
        """
        cap = self._clock() + timedelta(seconds=SESSION_LIFETIME_SECONDS)
        await self._identity.open_session(
            UserIdentityInput(
                issuer=verified.issuer,
                subject=verified.subject,
                display_name=verified.display_name,
                email=verified.email,
                grant_platform_admin=verified.grant_platform_admin,
            ),
            token=token,
            expires_at=min(verified.expires_at, cap),
        )


@contextmanager
def _failing_as(failure: type[Exception], *errors: type[Exception]) -> Iterator[None]:
    """
    Turn the given errors into one sign-in failure that does not reveal its cause.

    :param failure: the error to raise instead.
    :param errors: the error types that mean the sign-in failed.
    :raises Exception: ``failure``, chained to the original error.
    :yields: None while the exception translation scope is active.
    """
    try:
        yield
    except errors as error:
        raise failure("sign-in failed") from error
