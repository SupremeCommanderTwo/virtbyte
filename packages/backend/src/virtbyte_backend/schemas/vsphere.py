"""
Pydantic v2 API schemas for vSphere-style tags, tag assignments, and multi-tier vApps.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from virtbyte_backend.domain.bulk_vm import BulkVmOperation
from virtbyte_backend.domain.vapps import VappPlanStep
from virtbyte_backend.models import ManagedVm, Tag, TagAssignment, TagCategory, Vapp, VappMember
from virtbyte_backend.schemas.compute import TaskAccepted

__all__ = [
    "BulkActionSkippedItem",
    "BulkTagVmActionRequest",
    "BulkTagVmActionResult",
    "TagAssignmentCreate",
    "TagAssignmentView",
    "TagCategoryCreate",
    "TagCategoryView",
    "TagCreate",
    "TagView",
    "VappActionRequest",
    "VappCreate",
    "VappExecutionResult",
    "VappMemberInput",
    "VappMemberView",
    "VappPlanStepView",
    "VappUpdate",
    "VappView",
]

TagCardinality = Literal["single", "multiple"]
TagColor = Literal["indigo", "emerald", "amber", "rose", "sky", "violet", "teal", "slate"]
TagResourceKind = Literal["vm", "vapp", "node", "storage_pool", "network", "disk"]

VappShutdownAction = Literal["shutdown", "poweroff"]
VappStartupAction = Literal["power_on", "none"]
VappDirection = Literal["start", "stop", "snapshot"]


class StrictModel(BaseModel):
    """
    Base API schema rejecting unknown keys.
    """

    model_config = ConfigDict(extra="forbid")


class TagCreate(StrictModel):
    """
    Request payload for creating one tag inside a category.
    """

    name: str = Field(min_length=1, max_length=64)
    color: TagColor = "indigo"
    description: str = Field(default="", max_length=256)


class TagView(BaseModel):
    """
    Serialized tag returned inside category listings and resource tags.
    """

    id: UUID
    category_id: UUID
    category_name: str | None = None
    name: str
    color: str
    description: str
    assigned_count: int = 0
    created_at: datetime


class TagCategoryCreate(StrictModel):
    """
    Request payload for defining a vSphere tag category.
    """

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=512)
    cardinality: TagCardinality = "multiple"
    associable_types: list[TagResourceKind] = Field(default=["vm", "vapp"])
    global_scope: bool = False


class TagCategoryView(BaseModel):
    """
    Serialized tag category including its child tags.
    """

    id: UUID
    project_id: UUID | None
    name: str
    description: str
    cardinality: TagCardinality
    associable_types: list[str]
    tags: list[TagView] = Field(default_factory=list)
    created_at: datetime

    @classmethod
    def of(cls, category: TagCategory, tags: list[TagView]) -> TagCategoryView:
        """
        Build a ``TagCategoryView`` from ORM category row and serialized tags.

        :param category: category ORM instance.
        :param tags: serialized child tags.
        :return: A ``TagCategoryView`` from ORM category row and serialized tags.
        """
        return cls(
            id=category.id,
            project_id=category.project_id,
            name=category.name,
            description=category.description,
            cardinality="single" if category.cardinality == "single" else "multiple",
            associable_types=list(category.associable_types or []),
            tags=tags,
            created_at=category.created_at,
        )


class TagAssignmentCreate(StrictModel):
    """
    Attach a tag to a VM, vApp, disk, node, storage pool, or network.
    """

    tag_id: UUID
    resource_kind: TagResourceKind
    resource_id: UUID
    replace_single: bool = True


class TagAssignmentView(BaseModel):
    """
    One active resource tag association with display metadata.
    """

    id: UUID
    tag_id: UUID
    category_id: UUID
    category_name: str
    tag_name: str
    color: str
    cardinality: TagCardinality
    resource_kind: TagResourceKind
    resource_id: UUID
    assigned_by_user_id: UUID | None
    assigned_at: datetime

    @classmethod
    def of(cls, assignment: TagAssignment, tag: Tag, category: TagCategory) -> TagAssignmentView:
        """
        Build a ``TagAssignmentView`` from joined ORM instances.

        :param assignment: assignment ORM instance.
        :param tag: tag ORM instance.
        :param category: category ORM instance.
        :return: A ``TagAssignmentView`` from joined ORM instances.
        """
        return cls(
            id=assignment.id,
            tag_id=tag.id,
            category_id=category.id,
            category_name=category.name,
            tag_name=tag.name,
            color=tag.color,
            cardinality="single" if category.cardinality == "single" else "multiple",
            resource_kind=TypeAdapter(TagResourceKind).validate_python(assignment.resource_kind, strict=True),
            resource_id=assignment.resource_id,
            assigned_by_user_id=assignment.assigned_by_user_id,
            assigned_at=assignment.assigned_at,
        )


class BulkTagVmActionRequest(StrictModel):
    """
    Queue a coordinated power or snapshot operation on every project VM carrying one tag.
    """

    operation: BulkVmOperation
    reason: str = Field(default="bulk tag action", min_length=1, max_length=512)
    snapshot_name_prefix: str = Field(default="tag-snap", min_length=1, max_length=80)


class BulkActionSkippedItem(BaseModel):
    """
    Explains why an individual VM in a bulk tag or vApp operation was skipped.
    """

    vm_id: UUID
    vm_name: str
    reason: str


class BulkTagVmActionResult(BaseModel):
    """
    Summary of tasks queued vs VMs skipped for a bulk tag action.
    """

    tag_id: UUID
    tag_name: str
    operation: BulkVmOperation
    requested_count: int
    queued: list[TaskAccepted]
    skipped: list[BulkActionSkippedItem]


class VappMemberInput(StrictModel):
    """
    Configures one VM tier inside a multi-tier vApp.
    """

    vm_id: UUID
    boot_order: int = Field(default=1, ge=1, le=100)
    start_delay_seconds: int = Field(default=0, ge=0, le=3600)
    stop_delay_seconds: int = Field(default=0, ge=0, le=3600)
    wait_for_guest: bool = False
    startup_action: VappStartupAction = "power_on"


class VappCreate(StrictModel):
    """
    Request payload to create a multi-tier vApp.
    """

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)
    shutdown_action: VappShutdownAction = "shutdown"
    members: list[VappMemberInput] = Field(default_factory=list)


class VappUpdate(StrictModel):
    """
    Partial update payload for a vApp's metadata or tier membership list.
    """

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    shutdown_action: VappShutdownAction | None = None
    members: list[VappMemberInput] | None = None


class VappMemberView(BaseModel):
    """
    Serialized vApp member enriched with live VM runtime state.
    """

    id: UUID
    vm_id: UUID
    vm_name: str
    vm_display_name: str
    observed_state: str
    desired_power: str
    generation: int
    boot_order: int
    start_delay_seconds: int
    stop_delay_seconds: int
    wait_for_guest: bool
    startup_action: VappStartupAction

    @classmethod
    def of(cls, member: VappMember, vm: ManagedVm, observed_state: str) -> VappMemberView:
        """
        Build a ``VappMemberView`` from joined ORM rows and runtime power state.

        :param member: vApp member row.
        :param vm: managed VM row.
        :param observed_state: observed VM runtime power state.
        :return: A ``VappMemberView`` from joined ORM rows and runtime power state.
        """
        return cls(
            id=member.id,
            vm_id=vm.id,
            vm_name=vm.name,
            vm_display_name=vm.display_name or vm.name,
            observed_state=observed_state,
            desired_power=vm.desired_power,
            generation=vm.generation,
            boot_order=member.boot_order,
            start_delay_seconds=member.start_delay_seconds,
            stop_delay_seconds=member.stop_delay_seconds,
            wait_for_guest=member.wait_for_guest,
            startup_action="none" if member.startup_action == "none" else "power_on",
        )


class VappView(BaseModel):
    """
    Serialized vApp with ordered member tiers.
    """

    id: UUID
    project_id: UUID
    owner_user_id: UUID | None
    name: str
    description: str
    shutdown_action: VappShutdownAction
    members: list[VappMemberView] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, vapp: Vapp, members: list[VappMemberView]) -> VappView:
        """
        Build a sorted ``VappView`` from a ``Vapp`` ORM row and serialized member entries.

        :param vapp: vApp ORM instance.
        :param members: serialized member entries.
        :return: A sorted ``VappView`` from a ``Vapp`` ORM row and serialized member entries.
        """
        ordered = sorted(members, key=lambda m: (m.boot_order, m.vm_display_name.lower()))
        return cls(
            id=vapp.id,
            project_id=vapp.project_id,
            owner_user_id=vapp.owner_user_id,
            name=vapp.name,
            description=vapp.description,
            shutdown_action="poweroff" if vapp.shutdown_action == "poweroff" else "shutdown",
            members=ordered,
            created_at=vapp.created_at,
            updated_at=vapp.updated_at,
        )


class VappPlanStepView(BaseModel):
    """
    One ordered step inside a vApp execution schedule preview.
    """

    tier_index: int
    boot_order: int
    vm_id: UUID
    vm_name: str
    operation: str
    delay_seconds: int
    cumulative_delay_seconds: int
    wait_for_guest: bool

    @classmethod
    def of(cls, step: VappPlanStep) -> VappPlanStepView:
        """
        Build a ``VappPlanStepView`` from a domain ``VappPlanStep``.

        :param step: domain execution plan step.
        :return: A ``VappPlanStepView`` from a domain ``VappPlanStep``.
        """
        return cls(
            tier_index=step.tier_index,
            boot_order=step.boot_order,
            vm_id=step.vm_id,
            vm_name=step.vm_name,
            operation=step.operation,
            delay_seconds=step.delay_seconds,
            cumulative_delay_seconds=step.cumulative_delay_seconds,
            wait_for_guest=step.wait_for_guest,
        )


class VappActionRequest(StrictModel):
    """
    Optional overrides when triggering vApp start, stop, or snapshot orchestration.
    """

    reason: str = Field(default="vApp orchestrated shutdown", min_length=1, max_length=512)
    snapshot_name_prefix: str = Field(default="vapp-snap", min_length=1, max_length=80)


class VappExecutionResult(BaseModel):
    """
    Result of queueing an orchestrated vApp start, reverse shutdown, or snapshot wave.
    """

    vapp_id: UUID
    vapp_name: str
    direction: VappDirection
    plan: list[VappPlanStepView]
    queued: list[TaskAccepted]
    skipped: list[BulkActionSkippedItem]
