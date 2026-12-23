"""
Who is calling and which request it is: the signed-in principal, CSRF proofs and the request id.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Final
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from starlette.requests import HTTPConnection

from virtbyte_backend.dependencies.services import get_automation_service, get_identity_service, get_project_service
from virtbyte_backend.dependencies.state import get_csrf, get_metrics_access, get_oidc, get_settings
from virtbyte_backend.domain.permissions import PERMISSION_DESCRIPTORS, InventoryVisibility
from virtbyte_backend.domain.principals import LOCAL_OPERATOR, Permission, Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.security.csrf import CsrfError, CsrfGuard
from virtbyte_backend.security.metrics_token import MetricsAccess
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.services.operations_ha import AutomationService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.settings import BackendSettings, is_loopback_host

__all__ = [
    "OPERATOR_COOKIE",
    "SESSION_COOKIE",
    "authenticate",
    "csrf_binding",
    "current_principal",
    "get_request_id",
    "platform_admin",
    "require_csrf",
    "require_inventory_visibility",
    "require_metrics_access",
    "require_project_capability",
    "require_project_permission",
    "require_resource_permission",
    "require_vm_permission",
]

SESSION_COOKIE: Final[str] = "virtbyte_session"
OPERATOR_COOKIE: Final[str] = "virtbyte_operator"
SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")


def csrf_binding(connection: HTTPConnection, oidc: OidcProvider | None) -> str | None:
    """
    Return the cookie value that CSRF proofs of this browser are bound to.

    :param connection: the request or WebSocket being served.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :return: the session cookie (OIDC or signed-in local user) or operator cookie, if present.
    """
    if oidc is not None or SESSION_COOKIE in connection.cookies:
        return connection.cookies.get(SESSION_COOKIE)

    return connection.cookies.get(OPERATOR_COOKIE)


async def current_principal(
    request: Request,
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
    automation: Annotated[AutomationService, Depends(get_automation_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> Principal:
    """
    Authenticate the request via Bearer API token or browser session/local operator.

    :param request: the request being served.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param identity: resolves session cookies.
    :param automation: resolves scoped Bearer API tokens.
    :param settings: backend settings deciding whether local mode requires explicit login.
    """
    bearer = _bearer_token(request)
    if bearer is not None:
        token_principal = await automation.authenticate_bearer(bearer)
        if token_principal is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or revoked API token")

        return token_principal

    return await authenticate(request, oidc, identity, local_require_login=settings.local_require_login)


async def authenticate(
    connection: HTTPConnection,
    oidc: OidcProvider | None,
    identity: IdentityService,
    *,
    local_require_login: bool = False,
) -> Principal:
    """
    Authenticate a request or a WebSocket by its cookies.

    :param connection: the connection being served.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param identity: resolves session cookies.
    :param local_require_login: whether local mode refuses unauthenticated requests until logged in.
    :raises HTTPException: 401 if nobody is signed in, 403 if local mode is reached
        through a non-loopback host.
    """
    principal = await _session_principal(connection, identity)
    if oidc is None:
        if principal is not None:
            return principal

        if local_require_login:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")

        return _local_operator(connection)

    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")

    return principal


async def platform_admin(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
    """
    Require platform authority: host inventory is never shown to project members.

    :param principal: the authenticated caller.
    :raises HTTPException: 403 if the caller is not a platform admin.
    """
    if not principal.platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "platform admin required")

    return principal


def require_inventory_visibility(visibility: InventoryVisibility) -> Callable[..., Awaitable[Principal]]:
    """
    Require a platform administrator or a project grant permitting the requested shared inventory.

    :param visibility: inventory kind declared in the canonical permission catalog.
    """
    capabilities = tuple(item.key for item in PERMISSION_DESCRIPTORS if visibility in item.inventory_visibility)

    async def _guard(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        """
        Authorize access to the requested inventory.

        :param principal: authenticated caller.
        """
        if not principal.has_any_capability(*capabilities):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"{visibility} visibility required")

        return principal

    return _guard


async def require_metrics_access(
    request: Request, access: Annotated[MetricsAccess | None, Depends(get_metrics_access)]
) -> None:
    """
    Authorize an enabled Prometheus exporter using its dedicated host policy and bearer credential.

    :param request: incoming scrape request.
    :param access: configured exporter authorization.
    """
    if access is None or _request_hostname(request) not in access.allowed_hosts:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    if not access.token.matches(request.headers.get("authorization")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})


async def require_csrf(
    request: Request,
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    csrf: Annotated[CsrfGuard, Depends(get_csrf)],
    automation: Annotated[AutomationService, Depends(get_automation_service)],
) -> None:
    """
    Reject a state-changing request that lacks a valid CSRF proof or valid Bearer API token.

    :param request: the request being served.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param csrf: the CSRF guard.
    :param automation: validates programmatic Bearer API tokens.
    :raises CsrfError: if the proof is missing or wrong; the API answers 403.
    """
    if request.method in SAFE_METHODS:
        return

    bearer = _bearer_token(request)
    if bearer is not None and await automation.authenticate_bearer(bearer) is not None:
        return

    binding = csrf_binding(request, oidc)
    if binding is None:
        raise CsrfError("no browser binding")

    csrf.verify(binding=binding, token=request.headers.get("x-csrf-token"), origin=request.headers.get("origin"))


def get_request_id(request: Request) -> str:
    """
    Return the caller's request id if it is well formed, else a new one.

    :param request: the request being served.
    :return: The caller's request id if it is well formed, else a new one.
    """
    supplied = request.headers.get("x-request-id", "")
    return supplied if REQUEST_ID_PATTERN.fullmatch(supplied) else str(uuid.uuid4())


def require_project_permission(permission: Permission) -> Callable[..., Awaitable[Principal]]:
    """
    Build a FastAPI dependency enforcing ``permission`` on path ``project_id``.

    :param permission: project-level permission enum member.
    :return: A FastAPI dependency enforcing ``permission`` on path ``project_id``.
    """

    async def _guard(
        project_id: UUID,
        principal: Annotated[Principal, Depends(current_principal)],
        projects: Annotated[ProjectService, Depends(get_project_service)],
    ) -> Principal:
        """
        Verify ``principal`` holds ``permission`` on ``project_id``.

        :param project_id: project UUID path parameter.
        :param principal: authenticated caller.
        :param projects: project authorization service.
        """
        await projects.require_permission(principal, project_id, permission)
        return principal

    return _guard


def require_project_capability(capability: str) -> Callable[..., Awaitable[Principal]]:
    """
    Build a FastAPI dependency enforcing fine-grained ``capability`` on path ``project_id``.

    :param capability: catalog capability string (for example ``vm.provision``).
    :return: A FastAPI dependency enforcing fine-grained ``capability`` on path ``project_id``.
    """

    async def _guard(
        project_id: UUID,
        principal: Annotated[Principal, Depends(current_principal)],
        projects: Annotated[ProjectService, Depends(get_project_service)],
    ) -> Principal:
        """
        Verify ``principal`` holds ``capability`` on ``project_id``.

        :param project_id: project UUID path parameter.
        :param principal: authenticated caller.
        :param projects: project authorization service.
        """
        await projects.require_capability(principal, project_id, capability)
        return principal

    return _guard


def require_resource_permission(
    resource_kind: str,
    id_param: str,
    required_permission: str,
    *,
    missing_as_forbidden: bool = False,
) -> Callable[..., Awaitable[Principal]]:
    """
    Build a FastAPI dependency enforcing membership, scope, ownership, custom role, and object ACL checks.

    :param resource_kind: resource type identifier (``vm``, ``disk``, ``ip_allocation``, ``security_group``).
    :param id_param: route path parameter name containing the resource UUID.
    :param required_permission: catalog permission required.
    :param missing_as_forbidden: raise 403 instead of 404 when caller is not a member of ``project_id``.
    :return: A FastAPI dependency enforcing membership, scope, ownership, custom role, and object ACL checks.
    """

    async def _guard(
        project_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        projects: Annotated[ProjectService, Depends(get_project_service)],
    ) -> Principal:
        """
        Verify ``principal`` holds ``required_permission`` on path resource ``id_param``.

        :param project_id: project UUID path parameter.
        :param request: HTTP request providing resolved path parameter ``id_param``.
        :param principal: authenticated caller.
        :param projects: project authorization service.
        """
        raw_id = request.path_params.get(id_param)
        try:
            resource_id = UUID(str(raw_id))
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {id_param}") from error

        await projects.require_resource_permission(
            principal,
            ResourceRef(project_id, resource_kind, resource_id),
            ResourcePermission(required_permission, missing_as_forbidden=missing_as_forbidden),
        )
        return principal

    return _guard


def require_vm_permission(
    required_permission: str, *, missing_as_forbidden: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """
    Build a FastAPI dependency enforcing ``required_permission`` on path ``project_id`` and ``vm_id``.

    :param required_permission: catalog permission required on the VM.
    :param missing_as_forbidden: raise 403 instead of 404 when caller is not a member of ``project_id``.
    :return: A FastAPI dependency enforcing ``required_permission`` on path ``project_id`` and ``vm_id``.
    """
    return require_resource_permission("vm", "vm_id", required_permission, missing_as_forbidden=missing_as_forbidden)


async def _session_principal(connection: HTTPConnection, identity: IdentityService) -> Principal | None:
    """
    Resolve the session cookie, if the browser sent one.

    :param connection: the connection being served.
    :param identity: resolves session cookies.
    :return: The session cookie, if the browser sent one.
    """
    token = connection.cookies.get(SESSION_COOKIE)
    if not token:
        return None

    return await identity.principal_for_session(token)


def _local_operator(request: HTTPConnection) -> Principal:
    """
    Return the local operator, if the request came to a loopback host name.

    :param request: the request or WebSocket being served.
    :raises HTTPException: 403 if the Host header is not loopback.
    :return: The local operator, if the request came to a loopback host name.
    """
    if not is_loopback_host(_request_hostname(request)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "local mode is loopback-only")

    return LOCAL_OPERATOR


def _request_hostname(connection: HTTPConnection) -> str | None:
    """
    Parse the HTTP Host authority, including bracketed IPv6 and optional ports.

    :param connection: incoming request or WebSocket.
    """
    authority = connection.headers.get("host", "")
    if not authority or any(char.isspace() for char in authority):
        return None

    try:
        parsed = urlsplit(f"//{authority}")
        malformed = parsed.netloc != authority or parsed.username is not None
        if malformed or parsed.port == 0:
            return None
    except ValueError:
        return None

    return parsed.hostname


def _bearer_token(connection: HTTPConnection) -> str | None:
    """
    Extract an explicit ``Authorization: Bearer <token>`` value if present.

    :param connection: incoming HTTP request connection.
    """
    header = connection.headers.get("authorization")
    if not header:
        return None

    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None

    return token.strip()
