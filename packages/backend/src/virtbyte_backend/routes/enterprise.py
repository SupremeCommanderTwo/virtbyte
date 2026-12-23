"""
Enterprise identity (LDAP/SAML, custom roles, per-object ACLs, audit export)
and tenancy (usage metering, billing rates, showback, snapshot/backup space quotas) routes.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_identity_admin_service,
    get_project_service,
    get_settings,
    get_tenancy_service,
    platform_admin,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.enterprise import (
    AuditExportRecord,
    BillingRateUpdate,
    BillingRateView,
    IdentityProviderCreate,
    IdentityProviderTestResult,
    IdentityProviderView,
    ObjectPermissionCreate,
    ObjectPermissionView,
    ProjectQuotasUpdate,
    SamlLoginBody,
    SamlLoginResult,
    ShowbackView,
    TenancyOverview,
)
from virtbyte_backend.schemas.projects import ProjectView
from virtbyte_backend.services.enterprise import IdentityAdminService, TenancyService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.settings import BackendSettings

__all__ = ["acl_router", "identity_router", "tenancy_router"]

identity_router = APIRouter(prefix="/api/v1", tags=["enterprise-identity"])
acl_router = APIRouter(prefix="/api/v1/projects/{project_id}/acl", tags=["object-acl"])
tenancy_router = APIRouter(prefix="/api/v1", tags=["tenancy"])


@identity_router.get("/identity/providers", dependencies=[Depends(platform_admin)])
async def list_identity_providers(
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> list[IdentityProviderView]:
    """
    List configured AD/LDAP and SAML 2.0 providers; platform admins only.

    :param svc: enterprise identity service.
    :return: The list of configured AD/LDAP and SAML 2.0 providers; platform admins only.
    """
    return await svc.list_providers()


@identity_router.post("/identity/providers", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_identity_provider(
    body: IdentityProviderCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> IdentityProviderView:
    """
    Create an AD/LDAP or SAML 2.0 identity provider; platform admins only.

    :param body: provider configuration.
    :param principal: acting platform admin.
    :param svc: enterprise identity service.
    """
    return await svc.create_provider(body, actor=principal.actor)


@identity_router.delete(
    "/identity/providers/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_identity_provider(
    provider_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> None:
    """
    Delete a configured identity provider; platform admins only.

    :param provider_id: provider UUID.
    :param principal: acting platform admin.
    :param svc: enterprise identity service.
    """
    await svc.delete_provider(provider_id, actor=principal.actor)


@identity_router.post(
    "/identity/providers/{provider_id}/test",
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def test_identity_provider(
    provider_id: UUID,
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> IdentityProviderTestResult:
    """
    Verify LDAP/SAML provider config and generate AuthnRequest or filter validation details.

    :param provider_id: provider UUID.
    :param svc: enterprise identity service.
    :param settings: backend origin settings.
    """
    return await svc.test_provider(provider_id, public_origin=settings.public_origin)


@identity_router.post("/identity/saml/acs", dependencies=[Depends(require_csrf)])
async def saml_assertion_consumer(
    body: SamlLoginBody,
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> SamlLoginResult:
    """
    Validate a SAML 2.0 response assertion and upsert the corresponding user record.

    :param body: SAML provider id and base64 SAMLResponse XML.
    :param svc: enterprise identity service.
    """
    return await svc.saml_acs(body)


@identity_router.get("/audit/export", dependencies=[Depends(platform_admin)])
async def export_audit_trail(
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
    output_format: Literal["json", "csv"] = Query("json", alias="format"),
    since: datetime | None = None,
    actor: str | None = None,
    project_id: UUID | None = None,
    limit: int = Query(200, ge=1, le=1000),
) -> Response:
    """
    Export unified compute, identity and management audit records as JSON or formula-safe CSV.

    :param svc: enterprise identity service.
    :param output_format: ``json`` or ``csv``.
    :param since: optional lower UTC timestamp bound.
    :param actor: optional actor filter.
    :param project_id: optional project filter.
    :param limit: max rows returned.
    """
    if output_format == "csv":
        body = await svc.export_audit_csv(since=since, actor=actor, project_id=project_id, limit=limit)
        return Response(
            content=body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="virtbyte-audit.csv"'},
        )

    records: list[AuditExportRecord] = await svc.export_audit(
        since=since, actor=actor, project_id=project_id, limit=limit
    )
    import json

    payload = json.dumps([item.model_dump() for item in records])
    return Response(content=payload, media_type="application/json")


@acl_router.get("")
async def list_object_acl(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
    resource_kind: str | None = None,
    resource_id: UUID | None = None,
) -> list[ObjectPermissionView]:
    """
    List fine-grained object ACLs inside a project.

    :param project_id: project UUID.
    :param principal: authenticated caller.
    :param projects: project permission helper.
    :param svc: enterprise identity service.
    :param resource_kind: optional resource type filter.
    :param resource_id: optional resource UUID filter.
    :return: The list of fine-grained object ACLs inside a project.
    """
    entries = await svc.list_object_permissions(project_id, resource_kind=resource_kind, resource_id=resource_id)
    return await projects.visible_acls(principal, project_id, entries)


@acl_router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def grant_object_acl(
    project_id: UUID,
    body: ObjectPermissionCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> ObjectPermissionView:
    """
    Grant per-object permissions or custom role access to a user; allowed for admins or resource owners.

    :param project_id: project UUID.
    :param body: target user, resource kind/id and permissions.
    :param principal: acting admin or resource owner.
    :param projects: project RBAC helper.
    :param svc: enterprise identity service.
    """
    await projects.require_acl_manager(principal, project_id, body.resource_kind, body.resource_id)
    return await svc.grant_object_permission(project_id, body, actor=principal.actor)


@acl_router.delete("/{acl_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def revoke_object_acl(
    project_id: UUID,
    acl_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    svc: Annotated[IdentityAdminService, Depends(get_identity_admin_service)],
) -> None:
    """
    Revoke a per-object ACL entry; allowed for admins or the resource owner.

    :param project_id: project UUID.
    :param acl_id: ACL entry UUID.
    :param principal: acting admin or resource owner.
    :param projects: project RBAC helper.
    :param svc: enterprise identity service.
    """
    entries = await svc.list_object_permissions(project_id)
    target = next((item for item in entries if item.id == acl_id), None)
    if target is not None:
        await projects.require_acl_manager(principal, project_id, target.resource_kind, target.resource_id)
    elif not principal.platform_admin:
        await projects.require_acl_manager(principal, project_id, "vm", acl_id)

    await svc.revoke_object_permission(project_id, acl_id, actor=principal.actor)


@tenancy_router.get(
    "/projects/{project_id}/metering", dependencies=[Depends(require_project_permission(Permission.VIEW))]
)
async def get_project_metering(
    project_id: UUID,
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
) -> TenancyOverview:
    """
    Return project metering samples, live usage footprint and snapshot/backup space quotas.

    :param project_id: project UUID.
    :param tenancy: tenancy service.
    :return: Project metering samples, live usage footprint and snapshot/backup space quotas.
    """
    return await tenancy.get_overview(project_id)


@tenancy_router.post(
    "/projects/{project_id}/metering/sample",
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def sample_project_metering(
    project_id: UUID,
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
) -> TenancyOverview:
    """
    Record an immediate metering usage sample for a project; platform admins only.

    :param project_id: project UUID.
    :param tenancy: tenancy service.
    """
    return await tenancy.sample_usage(project_id)


@tenancy_router.get(
    "/projects/{project_id}/showback", dependencies=[Depends(require_project_permission(Permission.VIEW))]
)
async def get_project_showback(
    project_id: UUID,
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
    since: datetime | None = None,
    until: datetime | None = None,
) -> ShowbackView:
    """
    Compute showback/chargeback statement for a project over ``[since, until]``.

    :param project_id: project UUID.
    :param tenancy: tenancy service.
    :param since: optional window start timestamp.
    :param until: optional window end timestamp.
    :return: Showback/chargeback statement for a project over ``[since, until]``.
    """
    return await tenancy.showback(project_id, since=since, until=until)


@tenancy_router.patch("/projects/{project_id}/quotas", dependencies=[Depends(require_csrf)])
async def update_project_quotas(
    project_id: UUID,
    body: ProjectQuotasUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
) -> ProjectView:
    """
    Update compute, snapshot space and backup space quotas for a project; platform admins only.

    :param project_id: project UUID.
    :param body: quota overrides.
    :param principal: acting platform admin.
    :param tenancy: tenancy service.
    """
    return await tenancy.update_quotas(project_id, body, actor=principal.actor)


@tenancy_router.get("/tenancy/rates", dependencies=[Depends(platform_admin)])
async def get_billing_rates(
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
    project_id: UUID | None = None,
) -> BillingRateView:
    """
    Read active unit billing rates globally or for a project; platform admins only.

    :param tenancy: tenancy service.
    :param project_id: optional project UUID override.
    :return: Active unit billing rates globally or for a project; platform admins only.
    """
    return await tenancy.get_rate(project_id)


@tenancy_router.put("/tenancy/rates", dependencies=[Depends(require_csrf)])
async def set_billing_rates(
    body: BillingRateUpdate,
    principal: Annotated[Principal, Depends(platform_admin)],
    tenancy: Annotated[TenancyService, Depends(get_tenancy_service)],
) -> BillingRateView:
    """
    Configure unit showback billing rates globally or for a project; platform admins only.

    :param body: unit prices in cents.
    :param principal: acting platform admin.
    :param tenancy: tenancy service.
    """
    return await tenancy.set_rate(body, actor=principal.actor)
