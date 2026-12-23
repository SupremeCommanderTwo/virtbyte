"""
Pure domain tests for vSphere tag validation and multi-tier vApp boot/shutdown planning.
"""

from uuid import uuid4

import pytest

from virtbyte_backend.domain.tags import (
    TagAssignmentInput,
    TagCategoryRules,
    validate_category_types,
    validate_tag_assignment,
)
from virtbyte_backend.domain.vapps import VappPlanMember, build_vapp_plan


def test_validate_category_types_deduplicates_and_rejects_unknown() -> None:
    """
    Verify category resource-type validation rejects empty sets or unknown kinds.
    """
    assert validate_category_types(["vm", "vm", "vapp"]) == ["vm", "vapp"]

    with pytest.raises(ValueError, match="at least one"):
        validate_category_types([])

    with pytest.raises(ValueError, match="unknown resource kinds"):
        validate_category_types(["vm", "hypervisor_cluster"])


def test_validate_tag_assignment_enforces_types_and_single_cardinality() -> None:
    """
    Verify associable resource kind checks and single-tag replacement behavior.
    """
    existing_tag = uuid4()
    new_tag = uuid4()

    with pytest.raises(ValueError, match="does not allow tagging 'network'"):
        validate_tag_assignment(TagCategoryRules("single", ["vm"]), TagAssignmentInput("network", [], new_tag))

    assert validate_tag_assignment(
        TagCategoryRules("single", ["vm"]), TagAssignmentInput("vm", [existing_tag], existing_tag)
    ) == (True, [])

    with pytest.raises(ValueError, match="single-cardinality"):
        validate_tag_assignment(
            TagCategoryRules("single", ["vm"]), TagAssignmentInput("vm", [existing_tag], new_tag, False)
        )

    assert validate_tag_assignment(
        TagCategoryRules("single", ["vm"]), TagAssignmentInput("vm", [existing_tag], new_tag, True)
    ) == (False, [existing_tag])


def test_build_vapp_plan_orders_start_and_reverse_stop_with_cumulative_delays() -> None:
    """
    Verify ascending tier boot delays, descending tier shutdown delays, and manual exclusions.
    """
    db_id, app_id, web_id, aux_id = uuid4(), uuid4(), uuid4(), uuid4()
    members = [
        VappPlanMember(web_id, "web-01", 3, 20, 5, False, "power_on"),
        VappPlanMember(db_id, "db-01", 1, 0, 15, True, "power_on"),
        VappPlanMember(app_id, "app-01", 2, 15, 10, False, "power_on"),
        VappPlanMember(aux_id, "aux-01", 4, 10, 10, False, "none"),
    ]

    start_plan = build_vapp_plan(members, direction="start")
    assert [(s.vm_name, s.tier_index, s.operation, s.cumulative_delay_seconds) for s in start_plan] == [
        ("db-01", 1, "start", 0),
        ("app-01", 2, "start", 15),
        ("web-01", 3, "start", 35),
    ]
    assert start_plan[0].wait_for_guest is True

    stop_plan = build_vapp_plan(members, direction="stop", shutdown_action="poweroff")
    assert [(s.vm_name, s.tier_index, s.operation, s.cumulative_delay_seconds) for s in stop_plan] == [
        ("web-01", 1, "force_stop", 0),
        ("app-01", 2, "force_stop", 10),
        ("db-01", 3, "force_stop", 25),
    ]

    snap_plan = build_vapp_plan(members, direction="snapshot")
    assert len(snap_plan) == 4
    assert all(s.operation == "snapshot" and s.cumulative_delay_seconds == 0 for s in snap_plan)
