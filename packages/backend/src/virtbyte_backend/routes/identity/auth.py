"""
Browser sign-in routes: session info, OIDC SSO provider listing, login/callback, local login, and logout.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from virtbyte_backend.dependencies import (
    OPERATOR_COOKIE,
    SESSION_COOKIE,
    authenticate,
    csrf_binding,
    get_clock,
    get_csrf,
    get_identity_service,
    get_oidc,
    get_settings,
    get_sign_in_service,
    require_csrf,
)
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.schemas.identity import AuthProviderOption, LocalLoginRequest, ProjectRoleView, SessionInfo
from virtbyte_backend.security.csrf import CsrfGuard
from virtbyte_backend.security.tokens import new_token
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.services.identity.profiles import role_views_from_principal, validated_locale
from virtbyte_backend.services.sign_in import SignInService
from virtbyte_backend.settings import SESSION_LIFETIME_SECONDS, BackendSettings

__all__ = ["harden_auth_responses", "router"]

LOGIN_COOKIE: Final[str] = "virtbyte_login"
LOGIN_COOKIE_SECONDS: Final[int] = 600
OPERATOR_COOKIE_SECONDS: Final[int] = 1800

DEFAULT_FINISH_LOGIN_CODE: Final = ""
DEFAULT_FINISH_LOGIN_STATE: Final = ""

router = APIRouter(prefix="/auth", tags=["auth"])


async def harden_auth_responses(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """
    Keep authentication responses out of caches and referrers.

    :param request: the request being served.
    :param call_next: runs the rest of the application.
    """
    response = await call_next(request)
    if request.url.path.startswith("/auth/"):
        response.headers["cache-control"] = "no-store"
        response.headers["referrer-policy"] = "no-referrer"

    return response


@router.get("/providers")
async def list_auth_providers(
    sign_in: Annotated[SignInService, Depends(get_sign_in_service)],
) -> list[AuthProviderOption]:
    """
    List public OIDC SSO options available to unauthenticated browsers.

    :param sign_in: resolves primary env and enabled DB OIDC providers.
    :return: The list of public OIDC SSO options available to unauthenticated browsers.
    """
    return await sign_in.list_auth_options()


@router.get("/session")
async def read_session(
    request: Request,
    response: Response,
    identity: Annotated[IdentityService, Depends(get_identity_service)],
    sign_in: Annotated[SignInService, Depends(get_sign_in_service)],
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    csrf: Annotated[CsrfGuard, Depends(get_csrf)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> SessionInfo:
    """
    Describe the current session without requiring one.

    :param request: the request being served.
    :param response: lets the handler set the local operator cookie.
    :param identity: resolves session cookies.
    :param sign_in: lists configured OIDC SSO providers.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param csrf: issues the CSRF token.
    :param settings: decides whether cookies are secure and whether local login is required.
    :return: The current session without requiring one.
    """
    principal = await _optional_principal(request, oidc, identity, settings)
    binding = _binding_for(
        response,
        settings,
        csrf_binding(request, oidc),
        keep_existing=oidc is not None or (principal is not None and principal.user_id is not None),
    )
    user = await identity.get_user_record(principal.user_id) if principal and principal.user_id else None
    providers = [] if principal is not None else await sign_in.list_auth_options()

    return SessionInfo(
        mode="oidc" if oidc else "local",
        authenticated=principal is not None,
        display_name=principal.display_name if principal else None,
        platform_admin=principal.platform_admin if principal else False,
        project_roles=_role_views(principal),
        csrf_token=csrf.issue(binding) if binding and principal else None,
        user_id=principal.user_id if principal else None,
        username=user.username if user else None,
        email=user.email if user else None,
        avatar_url=user.avatar_url if user else None,
        locale=validated_locale(user.locale) if user else None,
        can_sign_out=bool(
            oidc is not None or settings.local_require_login or (principal and principal.user_id is not None)
        ),
        providers=providers,
    )


@router.post("/local/login")
async def local_login(
    body: LocalLoginRequest,
    response: Response,
    identity: Annotated[IdentityService, Depends(get_identity_service)],
    csrf: Annotated[CsrfGuard, Depends(get_csrf)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> SessionInfo:
    """
    Authenticate a local user account with username/email and password and open a browser session.

    :param body: login credentials.
    :param response: sets the session cookie.
    :param identity: verifies credentials and stores the browser session.
    :param csrf: issues CSRF proof bound to the new session cookie.
    :param settings: cookie security settings.
    :param clock: source of current UTC timestamp.
    """
    token = new_token()
    expires_at = clock() + timedelta(seconds=SESSION_LIFETIME_SECONDS)
    user, authenticated_principal = await identity.local_sign_in(
        username=body.username, password=body.password, token=token, expires_at=expires_at
    )
    _set_cookie(response, settings, _CookieSpec(SESSION_COOKIE, SESSION_LIFETIME_SECONDS), token)

    return SessionInfo(
        mode="local",
        authenticated=True,
        display_name=user.display_name,
        platform_admin=user.platform_admin,
        project_roles=role_views_from_principal(authenticated_principal),
        csrf_token=csrf.issue(token),
        user_id=user.id,
        username=user.username,
        email=user.email,
        avatar_url=user.avatar_url,
        locale=validated_locale(user.locale),
        can_sign_out=True,
    )


@router.get("/login")
async def begin_login(
    sign_in: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    provider_id: UUID | None = None,
) -> RedirectResponse:
    """
    Send the browser to the primary or selected OIDC provider.

    :param sign_in: starts the sign-in.
    :param settings: decides whether cookies are secure.
    :param provider_id: optional configured DB OIDC provider UUID (Keycloak / AD FS).
    """
    started = await sign_in.begin(provider_id=provider_id)
    redirect = RedirectResponse(started.url, status_code=status.HTTP_302_FOUND)
    _set_cookie(redirect, settings, _CookieSpec(LOGIN_COOKIE, LOGIN_COOKIE_SECONDS), started.browser_token)
    return redirect


@router.get("/callback")
async def finish_login(
    request: Request,
    sign_in: Annotated[SignInService, Depends(get_sign_in_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    code: str = DEFAULT_FINISH_LOGIN_CODE,
    state: str = DEFAULT_FINISH_LOGIN_STATE,
) -> RedirectResponse:
    """
    Complete a sign-in, exactly once, and start the browser session.

    :param request: the request, whose login cookie binds the sign-in to this browser.
    :param sign_in: finishes the sign-in.
    :param settings: decides whether cookies are secure.
    :param code: the authorization code from the provider.
    :param state: the ``state`` value from the provider.
    """
    session_token = await sign_in.finish(code=code, state=state, browser_token=request.cookies.get(LOGIN_COOKIE))
    redirect = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    redirect.delete_cookie(LOGIN_COOKIE, path="/")
    _set_cookie(redirect, settings, _CookieSpec(SESSION_COOKIE, SESSION_LIFETIME_SECONDS), session_token)
    return redirect


@router.post("/logout", dependencies=[Depends(require_csrf)])
async def logout(
    request: Request, response: Response, identity: Annotated[IdentityService, Depends(get_identity_service)]
) -> dict[str, bool]:
    """
    End this browser's Virtbyte session; the provider's session continues.

    :param request: the request being served.
    :param response: lets the handler clear the session cookie.
    :param identity: ends the session.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await identity.close_session(token)

    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"signed_out": True}


def _binding_for(
    response: Response,
    settings: BackendSettings,
    binding: str | None,
    *,
    keep_existing: bool,
) -> str | None:
    """
    Return the CSRF binding, giving a local browser an operator cookie if needed.

    :param response: carries the new cookie.
    :param settings: decides whether cookies are secure.
    :param binding: current CSRF binding.
    :param keep_existing: whether OIDC or a signed-in database session requires the existing binding.
    :return: The CSRF binding, giving a local browser an operator cookie if needed.
    """
    if keep_existing or binding is not None:
        return binding

    binding = new_token()
    _set_cookie(response, settings, _CookieSpec(OPERATOR_COOKIE, OPERATOR_COOKIE_SECONDS), binding)
    return binding


async def _optional_principal(
    request: Request,
    oidc: OidcProvider | None,
    identity: IdentityService,
    settings: BackendSettings,
) -> Principal | None:
    """
    Return the caller, or ``None`` if nobody is signed in.

    :param request: the request being served.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param identity: resolves session cookies.
    :param settings: backend configuration.
    :return: The caller, or ``None`` if nobody is signed in.
    """
    try:
        return await authenticate(request, oidc, identity, local_require_login=settings.local_require_login)
    except HTTPException as error:
        if error.status_code != status.HTTP_401_UNAUTHORIZED:
            raise

    return None


def _role_views(principal: Principal | None) -> list[ProjectRoleView]:
    """
    List a principal's project roles and scopes in a stable order.

    :param principal: the caller, or ``None``.
    :return: A principal's project roles and scopes in a stable order.
    """
    return role_views_from_principal(principal)


@dataclass(frozen=True, slots=True)
class _CookieSpec:
    """
    Name and browser lifetime of an authentication cookie.
    """

    name: str
    seconds: int


def _set_cookie(response: Response, settings: BackendSettings, cookie: _CookieSpec, value: str) -> None:
    """
    Set an HttpOnly, SameSite=Lax cookie that is Secure on HTTPS origins.

    :param response: the response to add the cookie to.
    :param settings: decides whether the cookie is secure.
    :param cookie: cookie name and browser lifetime.
    :param value: cookie value.
    """
    response.set_cookie(
        cookie.name,
        value,
        max_age=cookie.seconds,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
