"""
Pure domain tests for vLCM host compliance drift evaluation and nested inventory folder trees.
"""

from uuid import uuid4

import pytest

from virtbyte_backend.domain.folders import descendant_folder_ids, folder_path_map, validate_folder_move
from virtbyte_backend.domain.host_compliance import HostBaseline, HostComplianceInput, evaluate_host_compliance


def test_evaluate_host_compliance_detects_missing_prereqs_and_security_drift() -> None:
    """
    Verify compliance evaluator detects status, KVM, pools, networks, capabilities, and security patch drift.
    """
    baseline = HostBaseline(
        require_kvm=True,
        required_pools=("default", "shared-nvme"),
        required_networks=("default", "vlan-prod"),
        required_capabilities=("vm-actions-v1", "host-lifecycle-v1"),
        max_pending_security_patches=0,
    )
    node_id = uuid4()

    compliant = evaluate_host_compliance(
        baseline,
        HostComplianceInput(
            node_id=node_id,
            node_name="kvm-01",
            status="online",
            maintenance=False,
            kvm_accessible=True,
            active_pools={"default", "shared-nvme", "iso-store"},
            active_networks={"default", "vlan-prod"},
            capabilities=("vm-actions-v1", "host-lifecycle-v1"),
            pending_security_patches=0,
            patch_check_known=True,
        ),
    )
    assert compliant.compliant is True
    assert compliant.needs_patching is False
    assert compliant.drift_reasons == ()

    drifted = evaluate_host_compliance(
        baseline,
        HostComplianceInput(
            node_id=node_id,
            node_name="kvm-02",
            status="degraded",
            maintenance=False,
            kvm_accessible=False,
            active_pools={"default"},
            active_networks={"default"},
            capabilities=("vm-actions-v1",),
            pending_security_patches=3,
            patch_check_known=True,
        ),
    )
    assert drifted.compliant is False
    assert drifted.needs_patching is True
    assert any("status" in reason for reason in drifted.drift_reasons)
    assert any("KVM" in reason for reason in drifted.drift_reasons)
    assert any("shared-nvme" in reason for reason in drifted.drift_reasons)
    assert any("vlan-prod" in reason for reason in drifted.drift_reasons)
    assert any("host-lifecycle-v1" in reason for reason in drifted.drift_reasons)
    assert any("3 pending security updates" in reason for reason in drifted.drift_reasons)


def test_folder_tree_cycle_guards_descendants_and_breadcrumb_paths() -> None:
    """
    Verify self/descendant cycle rejection, transitive descendant closure, and folder display paths.
    """
    prod_id, pay_id, ledger_id, stage_id = uuid4(), uuid4(), uuid4(), uuid4()
    parent_by_id = {
        prod_id: None,
        pay_id: prod_id,
        ledger_id: pay_id,
        stage_id: None,
    }

    validate_folder_move(ledger_id, None, parent_by_id)
    validate_folder_move(ledger_id, stage_id, parent_by_id)

    with pytest.raises(ValueError, match="itself"):
        validate_folder_move(prod_id, prod_id, parent_by_id)

    with pytest.raises(ValueError, match="does not exist"):
        validate_folder_move(prod_id, uuid4(), parent_by_id)

    with pytest.raises(ValueError, match="subfolders"):
        validate_folder_move(prod_id, ledger_id, parent_by_id)

    assert descendant_folder_ids(prod_id, parent_by_id) == {prod_id, pay_id, ledger_id}
    assert descendant_folder_ids(stage_id, parent_by_id) == {stage_id}

    paths = folder_path_map(
        [
            (prod_id, None, "Production"),
            (pay_id, prod_id, "Payments"),
            (ledger_id, pay_id, "Ledger"),
            (stage_id, None, "Staging"),
        ]
    )
    assert paths == {
        prod_id: "Production",
        pay_id: "Production / Payments",
        ledger_id: "Production / Payments / Ledger",
        stage_id: "Staging",
    }
