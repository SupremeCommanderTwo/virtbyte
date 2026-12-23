"""
Pure domain validation helpers for vSphere-style tag categories, tags, and assignments.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

__all__ = [
    "TAG_CARDINALITIES",
    "TAG_COLORS",
    "TAG_RESOURCE_KINDS",
    "TagAssignmentInput",
    "TagCategoryRules",
    "validate_category_types",
    "validate_tag_assignment",
]

TAG_CARDINALITIES: tuple[str, ...] = ("single", "multiple")
TAG_COLORS: tuple[str, ...] = ("indigo", "emerald", "amber", "rose", "sky", "violet", "teal", "slate")
TAG_RESOURCE_KINDS: tuple[str, ...] = ("vm", "vapp", "node", "storage_pool", "network", "disk")


def validate_category_types(resource_kinds: Sequence[str]) -> list[str]:
    """
    Validate and deduplicate associable resource kinds for a tag category.

    :param resource_kinds: requested resource kinds from the catalog.
    :raises ValueError: if empty or containing an unknown resource kind.
    """
    cleaned = list(dict.fromkeys(kind.strip() for kind in resource_kinds if kind.strip()))
    if not cleaned:
        raise ValueError("specify at least one associable resource type")

    unknown = [kind for kind in cleaned if kind not in TAG_RESOURCE_KINDS]
    if unknown:
        raise ValueError(f"unknown resource kinds: {', '.join(unknown)}")

    return cleaned


@dataclass(frozen=True, slots=True)
class TagCategoryRules:
    """
    Category cardinality and allowed resource kinds.
    """

    cardinality: str
    associable_types: Sequence[str]


@dataclass(frozen=True, slots=True)
class TagAssignmentInput:
    """
    Target resource kind, existing category tags, and requested replacement behavior.
    """

    resource_kind: str
    existing_category_tag_ids: Sequence[UUID]
    target_tag_id: UUID
    replace_single: bool = True


def validate_tag_assignment(category: TagCategoryRules, assignment: TagAssignmentInput) -> tuple[bool, list[UUID]]:
    """
    Validate a tag attachment and resolve single-cardinality replacements.

    :param category: category restrictions.
    :param assignment: target resource, requested tag and replacement choice.
    :return: whether already present and tag IDs to remove.
    :raises ValueError: for disallowed resource kinds or cardinality conflicts.
    """
    if assignment.resource_kind not in TAG_RESOURCE_KINDS:
        raise ValueError(f"unsupported resource kind: {assignment.resource_kind}")

    disallowed_kind = category.associable_types and assignment.resource_kind not in category.associable_types
    if disallowed_kind:
        raise ValueError(f"category does not allow tagging '{assignment.resource_kind}' resources")

    if assignment.target_tag_id in assignment.existing_category_tag_ids:
        return True, []

    if category.cardinality == "single" and assignment.existing_category_tag_ids:
        if not assignment.replace_single:
            raise ValueError("single-cardinality category already has a tag assigned to this resource")

        return False, list(assignment.existing_category_tag_ids)

    return False, []
