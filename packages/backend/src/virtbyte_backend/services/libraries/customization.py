"""
OS Customization Specification management and typed Cloud-Init rendering.
"""

from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.libraries import render_cloud_init, validate_static_network
from virtbyte_backend.errors import (
    CustomizationSpecConflictError,
    CustomizationSpecNotFoundError,
    DuplicateError,
    ProjectMissingError,
)
from virtbyte_backend.models import CustomizationSpec
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.libraries import LibraryRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.libraries import (
    CustomizationSpecCreate,
    CustomizationSpecUpdate,
    CustomizationSpecView,
)
from virtbyte_contracts.commands import CloudInitSpec

__all__ = ["CustomizationSpecManager"]


class CustomizationSpecManager:
    """
    CRUD and Cloud-Init rendering for reusable project OS Customization Specifications.
    """

    def __init__(
        self,
        libraries: LibraryRepository,
        projects: ProjectRepository,
        audit: AuditRepository,
        clock: Clock,
    ) -> None:
        """
        Initialise the customization specification manager.

        :param libraries: content library and customization repository.
        :param projects: project repository for existence locking.
        :param audit: audit repository.
        :param clock: clock source.
        """
        self._libraries = libraries
        self._projects = projects
        self._audit = audit
        self._clock = clock

    async def list_specs(self, project_id: UUID) -> list[CustomizationSpecView]:
        """
        List all OS customization specifications owned by ``project_id``.

        :param project_id: owning project UUID.
        :return: All OS customization specifications owned by ``project_id``.
        """
        specs = await self._libraries.list_specs(project_id)
        return [CustomizationSpecView.of(spec) for spec in specs]

    async def create_spec(
        self, project_id: UUID, body: CustomizationSpecCreate, *, actor: str
    ) -> CustomizationSpecView:
        """
        Create a reusable OS Customization Specification inside ``project_id``.

        :param project_id: owning project UUID.
        :param body: hostname pattern, guest identity, network and package settings.
        :param actor: acting operator audit label.
        """
        if await self._projects.lock(project_id) is None:
            raise ProjectMissingError(str(project_id))

        self._validate_spec_network(body.dhcp4, body.ipv4_cidr, body.gateway4, body.nameservers)
        spec = CustomizationSpec(
            project_id=project_id,
            name=body.name,
            os_family=body.os_family,
            hostname_pattern=body.hostname_pattern,
            username=body.username,
            ssh_authorized_keys=list(body.ssh_authorized_keys),
            timezone=body.timezone,
            dns_domain=body.dns_domain,
            ntp_servers=list(body.ntp_servers),
            dhcp4=body.dhcp4,
            ipv4_cidr=body.ipv4_cidr,
            gateway4=body.gateway4,
            nameservers=list(body.nameservers),
            packages=list(body.packages),
            description=body.description,
        )
        self._validate_render_preview(spec)
        try:
            await self._libraries.add_spec(spec)
        except DuplicateError as error:
            raise CustomizationSpecConflictError("customization specification name already exists") from error

        self._audit.identity_event(actor=actor, action="customization_spec.create", project_id=project_id)
        return CustomizationSpecView.of(spec)

    async def update_spec(
        self, project_id: UUID, spec_id: UUID, body: CustomizationSpecUpdate, *, actor: str
    ) -> CustomizationSpecView:
        """
        Update an existing OS Customization Specification in ``project_id``.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param body: fields to update.
        :param actor: acting operator audit label.
        """
        spec = await self._libraries.get_spec(project_id, spec_id)
        if spec is None:
            raise CustomizationSpecNotFoundError(str(spec_id))

        for field, value in body.model_dump(exclude_unset=True).items():
            setattr(spec, field, value)

        self._validate_spec_network(spec.dhcp4, spec.ipv4_cidr, spec.gateway4, list(spec.nameservers or []))
        self._validate_render_preview(spec)
        spec.updated_at = self._clock()
        self._audit.identity_event(actor=actor, action="customization_spec.update", project_id=project_id)
        return CustomizationSpecView.of(spec)

    async def delete_spec(self, project_id: UUID, spec_id: UUID, *, actor: str) -> None:
        """
        Delete an OS Customization Specification.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param actor: acting operator audit label.
        """
        spec = await self._libraries.get_spec(project_id, spec_id)
        if spec is None:
            raise CustomizationSpecNotFoundError(str(spec_id))

        await self._libraries.delete_spec(spec)
        self._audit.identity_event(actor=actor, action="customization_spec.delete", project_id=project_id)

    async def render_for_vm(self, project_id: UUID, spec_id: UUID, vm_name: str) -> CloudInitSpec:
        """
        Render a typed ``CloudInitSpec`` for ``vm_name`` from ``spec_id``.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param vm_name: provisioned VM name used to expand ``{name}``.
        """
        spec = await self._libraries.get_spec(project_id, spec_id)
        if spec is None:
            raise CustomizationSpecNotFoundError(str(spec_id))

        try:
            return render_cloud_init(spec, vm_name)
        except ValueError as error:
            raise CustomizationSpecConflictError(str(error)) from error

    @staticmethod
    def _validate_spec_network(
        dhcp4: bool, ipv4_cidr: str | None, gateway4: str | None, nameservers: list[str]
    ) -> None:
        """
        Validate static IPv4 parameters before writing to the database.

        :param dhcp4: whether DHCPv4 is enabled.
        :param ipv4_cidr: optional static IPv4 CIDR.
        :param gateway4: optional default gateway IPv4.
        :param nameservers: DNS resolver IPv4 addresses.
        """
        try:
            validate_static_network(dhcp4=dhcp4, ipv4_cidr=ipv4_cidr, gateway4=gateway4, nameservers=nameservers)
        except ValueError as error:
            raise CustomizationSpecConflictError(str(error)) from error

    @staticmethod
    def _validate_render_preview(spec: CustomizationSpec) -> None:
        """
        Verify that a spec with SSH keys renders cleanly as a ``CloudInitSpec``.

        :param spec: customization specification ORM model.
        """
        if not spec.ssh_authorized_keys:
            return

        try:
            render_cloud_init(spec, "sample-vm")
        except ValueError as error:
            raise CustomizationSpecConflictError(str(error)) from error
