"""
Request and response models of the templates API.
"""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from virtbyte_backend.domain.compute import hardware_sizing_refusal
from virtbyte_backend.models import VmTemplate
from virtbyte_backend.schemas.common import ResourceName, unix_ms
from virtbyte_backend.schemas.pagination import ForwardPage, Identified
from virtbyte_contracts.commands import HardwareProfile

__all__ = ["TemplateCreate", "TemplatePage", "TemplateView"]


class TemplateView(Identified):
    """
    An immutable template.
    """

    name: str
    image_version_id: UUID
    vcpus: int
    memory_mib: int
    disk_gib: int
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    created_at_unix_ms: int

    @classmethod
    def of(cls, template: VmTemplate) -> TemplateView:
        """
        Build the API view of a template.

        :param template: the template.
        :return: The API view of a template.
        """
        return cls(
            id=template.id,
            name=template.name,
            image_version_id=template.image_version_id,
            vcpus=template.vcpus,
            memory_mib=template.memory_mib,
            disk_gib=template.disk_gib,
            hardware=HardwareProfile.model_validate(template.hardware or {}),
            created_at_unix_ms=unix_ms(template.created_at),
        )


class TemplatePage(ForwardPage[TemplateView]):
    """
    A page of templates.
    """


class TemplateCreate(BaseModel):
    """
    The defaults of a new template.
    """

    model_config = ConfigDict(extra="forbid")

    name: ResourceName
    image_version_id: UUID
    vcpus: int = Field(ge=1, le=256)
    memory_mib: int = Field(ge=64, le=1_048_576)
    disk_gib: int = Field(ge=1, le=1024)
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)

    @model_validator(mode="after")
    def _valid_hardware_sizing(self) -> Self:
        """
        Ensure hardware topology and NUMA choices agree with vCPUs and memory.

        :raises ValueError: if sizing and hardware disagree.
        """
        refusal = hardware_sizing_refusal(self.vcpus, self.memory_mib, self.hardware)
        if refusal is not None:
            raise ValueError(refusal)

        return self
